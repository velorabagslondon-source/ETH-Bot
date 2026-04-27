"""
scheduler.py

Async scan scheduler and pipeline orchestrator.

Responsibilities:
  - Run the full engine pipeline every N seconds (from config)
  - Re-check PENDING_ENTRY candidates against entry validity
  - Check active trades for exit conditions
  - Manage portfolio state in memory
  - Update dashboard state
  - Dispatch signals via Telegram
  - Persist results to database
"""
from __future__ import annotations

import asyncio
import traceback
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set

from app.bot.telegram_bot import TelegramBot
from app.config import get_config
from app.dashboard.app import set_dashboard_state, _dashboard_state
from app.database.repository import Database
from app.deribit.client import DeribitClient
from app.deribit.models import MarketSnapshot
from app.engine import (
    stage0_event_risk,
    stage1_filter,
    stage2_volatility,
    stage3_eth_context,
    stage4_regime,
    stage5_expected_move,
    stage6_strategy,
    stage6b_entry_timing,
    stage7_scoring,
    stage8_exit_plan,
    stage9_portfolio,
    stage10_signal_gate,
)
from app.engine.stage9_portfolio import PortfolioState
from app.engine.stage10_signal_gate import SignalOutput
from app.logger import get_logger
from app.market_data.dvol_cache import DVOLCache
from app.market_data.event_calendar import EventCalendar
from app.market_data.price_client import PriceClient
from app.tracking.outcome_labeler import label_trade
from app.tracking.paper_fill_engine import PaperFillEngine, PaperTrade
from app.tracking.performance_tracker import PerformanceTracker
from app.utils.time_utils import generate_scan_id, utcnow
from app.utils.webhook import dispatch_webhook

# ── PREMIUM FEATURES ───────────────────────────────────────────────────────
from app.engine.premium_f1_momentum_confluence import run as run_momentum_confluence
from app.engine.premium_f2_orderflow import run as run_orderflow
from app.engine.premium_f3_frequency_controller import run as run_frequency_controller
from app.engine.premium_f4_vol_surface_arb import run as run_vol_surface_arb
from app.engine.premium_f5_confidence_calibrator import get_calibrator

MAX_KELLY_FRACTION = 0.25  # matches calibrator cap

log = get_logger("scheduler")
UTC = timezone.utc


class Scheduler:
    """
    Main async scan loop and pipeline orchestrator.
    Instantiated once by main.py and run as a long-lived async task.
    """

    def __init__(
        self,
        deribit_client: DeribitClient,
        db: Database,
        telegram: TelegramBot,
    ) -> None:
        self._client = deribit_client
        self._db = db
        self._telegram = telegram
        self._cfg = get_config()

        # Sub-components
        self._price_client = PriceClient(deribit_client)
        self._dvol_cache = DVOLCache(deribit_client)
        self._event_calendar = EventCalendar()
        self._fill_engine = PaperFillEngine()
        self._perf_tracker = PerformanceTracker()

        # In-memory state
        self._portfolio = PortfolioState()
        self._active_trades: Dict[str, PaperTrade] = {}   # signal_id → PaperTrade
        self._active_signals: Dict[str, SignalOutput] = {} # signal_id → SignalOutput
        self._pending_entry: Dict[str, SignalOutput] = {}  # instrument → SignalOutput
        self._daily_signal_count: int = 0
        self._signal_counter: int = 1
        self._running: bool = False
        self._last_scan_dt: Optional[datetime] = None
        # Feature 3: cumulative PnL time-series for equity curve
        self._pnl_history: list = []
        self._cumulative_pnl: float = 0.0

    # ── Main loop ──────────────────────────────────────────────────────────

    async def run(self) -> None:
        """Main scan loop. Runs until stop() is called."""
        self._running = True
        log.info("Scheduler started", scan_interval=self._cfg.scan_interval_seconds)

        # Load portfolio state from DB
        await self._restore_portfolio_state()

        # Track which UTC date the daily report was last sent
        self._last_daily_report_date: Optional[str] = None

        while self._running:
            try:
                await self._run_scan_cycle()
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.error("Scan cycle error", error=str(e), traceback=traceback.format_exc())
                await self._telegram.send_error_alert("scan_cycle", str(e))

            # ── Auto Daily Report (fires once per UTC day around 00:00–00:05) ──
            try:
                from datetime import timezone as _tz
                _now = datetime.now(_tz.utc)
                _today_str = _now.strftime("%Y-%m-%d")
                _is_report_window = _now.hour == 0 and _now.minute < 6
                if _is_report_window and self._last_daily_report_date != _today_str:
                    self._last_daily_report_date = _today_str
                    await self._dispatch_daily_report(_today_str)
            except Exception as _e:
                log.warning("Daily report dispatch error", error=str(_e))

            await asyncio.sleep(self._cfg.scan_interval_seconds)

        log.info("Scheduler stopped")

    async def stop(self) -> None:
        self._running = False

    # ── Daily Report ───────────────────────────────────────────────────────

    async def _dispatch_daily_report(self, date_str: str) -> None:
        """
        Fires once per UTC day (around 00:00–00:05).
        Sends a daily performance summary via Telegram and email.
        """
        log.info("Dispatching daily report", date=date_str)
        state     = _dashboard_state
        perf      = state.get("performance", {})
        portfolio = state.get("portfolio", {})
        eth_spot  = state.get("eth_spot", 0.0)

        win_rate     = perf.get("win_rate", 0) * 100
        total_pnl    = perf.get("total_pnl_usd", 0.0)
        total_trades = perf.get("total_trades", 0)
        wins         = perf.get("wins", 0)
        losses       = perf.get("losses", 0)
        pf           = perf.get("profit_factor", 0.0)
        exp          = perf.get("expectancy_usd", 0.0)
        open_t       = portfolio.get("open_trades", 0)
        daily_p      = portfolio.get("daily_premium", 0.0)
        daily_sigs   = self._daily_signal_count

        pnl_sgn = "+" if total_pnl >= 0 else ""
        wr_icon = "✅" if win_rate >= 50 else "⚠️"

        # ── Telegram ──
        tg_msg = (
            f"📊 *Daily Report — {date_str}*\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n"
            f"ETH Spot: *${eth_spot:,.0f}*\n\n"
            f"*All-Time Performance*\n"
            f"Total PnL: *{pnl_sgn}${total_pnl:,.2f}*\n"
            f"{wr_icon} Win Rate: *{win_rate:.1f}%*\n"
            f"Trades: *{total_trades}* ({wins}W / {losses}L)\n"
            f"Profit Factor: *{pf:.2f}*\n"
            f"Expectancy: *${exp:+.2f}* per trade\n\n"
            f"*Today*\n"
            f"Signals Sent: *{daily_sigs}*\n"
            f"Open Trades: *{open_t}*\n"
            f"Premium Spent: *${daily_p:.0f}*\n\n"
            f"_Auto daily report from ETH Signal Bot_"
        )
        try:
            await self._telegram.send_message(tg_msg)
            log.info("Daily report sent via Telegram", date=date_str)
        except Exception as exc:
            log.warning("Telegram daily report failed", error=str(exc))

        # ── Email ──
        try:
            from app.notifications.email_sender import send_daily_report, is_email_configured
            if is_email_configured():
                send_daily_report(perf, portfolio, eth_spot)
                log.info("Daily report sent via email", date=date_str)
        except Exception as exc:
            log.warning("Email daily report failed", error=str(exc))

        # ── Reset daily counters ──
        self._daily_signal_count = 0



    # ── Scan cycle ─────────────────────────────────────────────────────────

    async def _run_scan_cycle(self) -> None:
        now = utcnow()
        scan_id = generate_scan_id(now)
        log.info("Scan cycle starting", scan_id=scan_id)

        # ── 1. Assemble MarketSnapshot ─────────────────────────────────────
        snapshot = await self._build_snapshot(scan_id, now)
        if not snapshot:
            log.warning("Failed to build market snapshot; skipping scan", scan_id=scan_id)
            return

        self._last_scan_dt = now

        # ── AI Memory: record regime snapshot ─────────────────────────────
        try:
            from app.ai.ai_memory import get_memory
            get_memory().add_regime(
                bias           = getattr(snapshot, "bias", "UNKNOWN"),
                regime         = "PENDING",
                vol_regime     = "PENDING",
                eth_spot       = getattr(snapshot, "eth_spot", 0),
                dvol_rank      = getattr(snapshot, "dvol_rank_30d", 0),
                signals_issued = self._daily_signal_count,
            )
        except Exception:
            pass

        # ── 2. Stage 0: Event Risk ─────────────────────────────────────────
        event_result = await stage0_event_risk.run(snapshot, self._event_calendar)
        if event_result.blocked:
            await self._telegram.send_message(
                f"⚠️ Scan blocked — {event_result.reason}"
            )
            self._update_dashboard_state(snapshot, event_blocked=True, event_reason=event_result.reason)
            return

        # ── 3. Stage 1: Filter ─────────────────────────────────────────────
        candidates, rejected = stage1_filter.run(snapshot)
        if not candidates:
            log.info("No candidates after Stage 1 filter", scan_id=scan_id)
            self._update_dashboard_state(snapshot)
            return

        # ── 4. Stage 2: Volatility ─────────────────────────────────────────
        vol_contexts = stage2_volatility.run(snapshot, candidates)

        # ── 5. Stage 3: ETH Context ────────────────────────────────────────
        eth_ctx = stage3_eth_context.run(snapshot)

        # ── 6. Stage 4: Regime ─────────────────────────────────────────────
        first_vc = next(iter(vol_contexts.values()), None)
        regime = stage4_regime.run(snapshot, eth_ctx, first_vc)

        if not regime.is_tradeable:
            log.info("Regime not tradeable; skipping", regime=regime.regime, scan_id=scan_id)
            self._update_dashboard_state(snapshot)
            return

        # ── 7. Stage 5: Expected Move ──────────────────────────────────────
        em_contexts = stage5_expected_move.run(snapshot, candidates, vol_contexts)

        # ── 8. Stage 6: Strategy ───────────────────────────────────────────
        strategies = stage6_strategy.run(candidates, regime, eth_ctx, vol_contexts, em_contexts)

        # ── 9. Stage 6B: Entry Timing ──────────────────────────────────────
        ohlcv_1h = self._price_client._cache.get("1h:200")
        ohlcv_series = ohlcv_1h[1] if ohlcv_1h else None

        if ohlcv_series is None:
            from app.market_data.price_client import OHLCVSeries
            ohlcv_series = OHLCVSeries(snapshot.eth_ohlcv_1h)

        timing_results = stage6b_entry_timing.run(
            candidates, strategies, eth_ctx, ohlcv_series, reference_time=now
        )

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # PREMIUM FEATURE 1: Multi-Timeframe Momentum Confluence Engine
        # Boosts directional_edge score when 1h/4h/1d are all aligned.
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        ohlcv_4h_raw = None
        ohlcv_1d_raw = None
        if hasattr(self._price_client, '_cache'):
            ohlcv_4h_cache = self._price_client._cache.get("4h:100")
            ohlcv_1d_cache = self._price_client._cache.get("1d:60")
            if ohlcv_4h_cache:
                ohlcv_4h_raw = ohlcv_4h_cache[1].raw if hasattr(ohlcv_4h_cache[1], 'raw') else None
            if ohlcv_1d_cache:
                ohlcv_1d_raw = ohlcv_1d_cache[1].raw if hasattr(ohlcv_1d_cache[1], 'raw') else None

        momentum_result = run_momentum_confluence(
            ohlcv_1h=snapshot.eth_ohlcv_1h,
            ohlcv_4h=ohlcv_4h_raw or snapshot.eth_ohlcv_4h if hasattr(snapshot, 'eth_ohlcv_4h') else None,
            ohlcv_1d=ohlcv_1d_raw or snapshot.eth_ohlcv_1d if hasattr(snapshot, 'eth_ohlcv_1d') else None,
        )

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # PREMIUM FEATURE 2: Order Flow Imbalance Detector
        # Detects aggressive buying/selling via GEX, delta, PCVR.
        # Can unlock immediate (aggressive) entry on strong flow signals.
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        orderflow_result = run_orderflow(
            options=snapshot.options,
            eth_spot=snapshot.eth_spot,
        )

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # PREMIUM FEATURE 3: Dynamic Frequency Controller
        # Loosens or tightens gate thresholds based on opportunity.
        # In high-opportunity windows: up to 8 signals/day, B-grade enabled.
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        freq_result = run_frequency_controller(
            dvol_rank_30d=snapshot.dvol_rank_30d,
            bias_strength=eth_ctx.bias_strength,
            multi_tf_agreement=eth_ctx.multi_tf_agreement,
            orderflow_confidence=orderflow_result.flow_confidence,
            orderflow_direction=orderflow_result.flow_direction,
            eth_bias=eth_ctx.bias,
            base_a_plus=self._cfg.gate.score_threshold_a_plus,
            base_a=self._cfg.gate.score_threshold_a,
            base_b=self._cfg.gate.score_threshold_b,
            base_max_daily=self._cfg.gate.max_daily_signals,
            reference_time=now,
        )

        log.info(
            "PREMIUM: Frequency controller",
            mode=freq_result.mode,
            session=freq_result.session,
            opportunity=freq_result.opportunity_score,
            a_plus=freq_result.adjusted_a_plus_threshold,
            max_daily=freq_result.adjusted_max_daily_signals,
        )

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # PREMIUM FEATURE 4: Volatility Surface Arbitrage Scanner
        # Identifies structurally mispriced options for highest-accuracy setups.
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        vol_arb_result = run_vol_surface_arb(
            options=snapshot.options,
            eth_spot=snapshot.eth_spot,
        )

        if vol_arb_result.arb_signals:
            log.info(
                "PREMIUM: Vol surface mispricings found",
                count=len(vol_arb_result.arb_signals),
                premium_candidates=len(vol_arb_result.premium_candidates),
                term_shape=vol_arb_result.term_structure_shape,
            )

        # ── Apply premium score boosts to candidates BEFORE scoring ─────────
        # This is the key integration: premium features inject boosts into
        # the candidates' extended attributes so stage7 scoring picks them up.
        _premium_boosts: dict = {}  # instrument_name → total extra pts

        # Momentum confluence boost: applies to directional candidates
        if momentum_result.score_boost > 0:
            for opt in candidates:
                strat = strategies.get(opt.instrument_name)
                if not strat:
                    continue
                # Only boost if order flow + confluence agree on direction
                if (
                    momentum_result.dominant_direction == eth_ctx.bias
                    or momentum_result.momentum_burst
                ):
                    _premium_boosts[opt.instrument_name] = _premium_boosts.get(
                        opt.instrument_name, 0.0
                    ) + momentum_result.score_boost

        # Order flow boost: applies to all candidates when flow is confirmed
        if orderflow_result.score_boost > 0 and orderflow_result.flow_direction == eth_ctx.bias:
            for opt in candidates:
                _premium_boosts[opt.instrument_name] = _premium_boosts.get(
                    opt.instrument_name, 0.0
                ) + orderflow_result.score_boost

        # Vol arb boost: applies only to specifically mispriced candidates
        for instrument_name, arb_boost in vol_arb_result.premium_candidates.items():
            _premium_boosts[instrument_name] = _premium_boosts.get(
                instrument_name, 0.0
            ) + arb_boost

        # Attach boosts to candidates as extended attributes
        for opt in candidates:
            boost = _premium_boosts.get(opt.instrument_name, 0.0)
            if boost > 0:
                # Safely attach as attribute (OptionSummary is a dataclass)
                try:
                    object.__setattr__(opt, '_premium_score_boost', round(boost, 2))
                except (TypeError, AttributeError):
                    pass  # non-critical if model doesn't allow extra attrs

        # ── 10. Stage 7: Scoring (initial pass without portfolio bonus) ─────
        initial_scores = stage7_scoring.run(
            candidates, strategies, timing_results, vol_contexts,
            em_contexts, eth_ctx, regime, portfolio_clearance_bonus=0.0
        )

        # Apply premium boosts directly to initial score totals
        for name, score_result in initial_scores.items():
            boost = _premium_boosts.get(name, 0.0)
            if boost > 0:
                boosted_total = min(100.0, score_result.total_score + boost)
                score_result.total_score = round(boosted_total, 2)
                score_result.notes.append(f"premium_boost_{boost:.1f}pts")

        # ── 11. Stage 8: Exit Plans ────────────────────────────────────────
        exit_plans = stage8_exit_plan.run(
            candidates, initial_scores, timing_results, eth_ctx, reference_time=now
        )

        # ── 12. Stage 9: Portfolio Clearance ───────────────────────────────
        portfolio_results = stage9_portfolio.run(
            candidates, initial_scores, exit_plans, self._portfolio
        )

        # ── 13. Re-score with portfolio clearance bonus ────────────────────
        clearance_bonuses = {
            name: r.clearance_score_bonus
            for name, r in portfolio_results.items()
            if r.cleared
        }
        avg_bonus = (
            sum(clearance_bonuses.values()) / len(clearance_bonuses)
            if clearance_bonuses else 0.0
        )
        final_scores = stage7_scoring.run(
            candidates, strategies, timing_results, vol_contexts,
            em_contexts, eth_ctx, regime, portfolio_clearance_bonus=avg_bonus
        )

        # ── 14. Stage 10: Signal Gate ──────────────────────────────────────
        active_instrument_names: Set[str] = {
            s.instrument_name for s in self._active_signals.values()
        }
        active_instrument_names.update(self._pending_entry.keys())

        new_signals = stage10_signal_gate.run(
            candidates=candidates,
            scoring_results=final_scores,
            strategy_results=strategies,
            timing_results=timing_results,
            exit_plans=exit_plans,
            portfolio_results=portfolio_results,
            eth_spot=snapshot.eth_spot,
            bias=eth_ctx.bias,
            regime=regime.regime,
            dvol_rank_30d=snapshot.dvol_rank_30d,
            vol_contexts=vol_contexts,
            daily_signal_count=self._daily_signal_count,
            active_instrument_names=active_instrument_names,
            signal_counter=self._signal_counter,
            reference_time=now,
            # PREMIUM F3: inject dynamically adjusted thresholds
            _override_a_plus=freq_result.adjusted_a_plus_threshold,
            _override_a=freq_result.adjusted_a_threshold,
            _override_b=freq_result.adjusted_b_threshold,
            _override_max_daily=freq_result.adjusted_max_daily_signals,
            _override_send_b=freq_result.send_b_grade,
        )

        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        # PREMIUM FEATURE 5: Adaptive Confidence Calibrator
        # Uses historical win rates to fine-tune final score + Kelly sizing.
        # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
        calibrator = get_calibrator()
        calibrated_signals = []
        for signal in new_signals:
            cal_result = calibrator.calibrate(
                raw_score=signal.score,
                strategy=signal.strategy,
                regime=signal.regime,
                vol_regime=signal.vol_regime,
                session=freq_result.session,
                grade=signal.grade,
            )
            # Apply calibrated score
            signal.score = cal_result.calibrated_score
            # Adjust unit size by Kelly fraction (vs 100% = max position)
            if cal_result.kelly_fraction > 0:
                signal.unit_size_usd = round(
                    signal.unit_size_usd * (cal_result.kelly_fraction / MAX_KELLY_FRACTION),
                    2,
                )
            # Append calibration notes
            signal.notes.extend([
                f"winrate_{cal_result.historical_win_rate:.0%}",
                f"kelly_{cal_result.kelly_fraction:.2f}",
                f"calib_adj_{cal_result.score_adjustment:+.1f}",
            ])
            if cal_result.is_trusted:
                signal.notes.append("trusted_pattern")
            calibrated_signals.append(signal)
            log.info(
                "PREMIUM: Signal calibrated",
                signal_id=signal.signal_id,
                raw_score=new_signals[0].score if new_signals else 0,
                calibrated_score=cal_result.calibrated_score,
                win_rate=cal_result.historical_win_rate,
                kelly=cal_result.kelly_fraction,
            )
        new_signals = calibrated_signals

        self._signal_counter += len(new_signals)

        # ── 15. Dispatch new signals ───────────────────────────────────────
        for signal in new_signals:
            await self._dispatch_signal(signal)

        # ── 16. Re-check PENDING_ENTRY signals ─────────────────────────────
        await self._recheck_pending_entries(snapshot, now)

        # ── 17. Monitor active trades for exit conditions ──────────────────
        await self._monitor_active_trades(snapshot, now)

        # ── 18. Update dashboard state ────────────────────────────────────
        _premium_dashboard_state = {
            "momentum_confluence": {
                "score": momentum_result.confluence_score,
                "direction": momentum_result.dominant_direction,
                "burst": momentum_result.momentum_burst,
                "boost": momentum_result.score_boost,
            },
            "orderflow": {
                "direction": orderflow_result.flow_direction,
                "confidence": orderflow_result.flow_confidence,
                "gex_sign": orderflow_result.gex_sign,
                "pcvr": orderflow_result.put_call_volume_ratio,
                "aggressive_entry": orderflow_result.aggressive_entry,
            },
            "frequency_mode": {
                "mode": freq_result.mode,
                "session": freq_result.session,
                "opportunity": freq_result.opportunity_score,
                "max_daily": freq_result.adjusted_max_daily_signals,
                "send_b": freq_result.send_b_grade,
            },
            "vol_surface_arb": {
                "arb_count": len(vol_arb_result.arb_signals),
                "premium_candidates": len(vol_arb_result.premium_candidates),
                "term_shape": vol_arb_result.term_structure_shape,
                "overall_score": vol_arb_result.overall_arb_score,
                "rr_25d": vol_arb_result.rr_25d,
            },
            "calibration": get_calibrator().get_summary(),
        }
        self._update_dashboard_state(snapshot, premium_state=_premium_dashboard_state)

        # ── v5: Regime transition tracker ─────────────────────────────────
        try:
            from app.engine.regime_tracker import get_regime_tracker
            from app.dashboard.app import _dashboard_state as _ds
            multi_tf_snapshot = _premium_dashboard_state.get("multi_tf", {})
            _rt = get_regime_tracker()
            _transition = _rt.record(multi_tf_snapshot, _ds)
            if _transition:
                log.info(
                    "Regime transition logged",
                    from_regime=_transition.from_regime,
                    to_regime=_transition.to_regime,
                )
        except Exception as _rt_exc:
            log.warning("Regime tracker error", error=str(_rt_exc))

        # ── v5: Extended alert rules (regime change, open-trade limit, etc.) ──
        try:
            from app.dashboard.app import _dashboard_state as _ds2
            from app.alerts.alert_manager import alert_manager as _am
            _am.evaluate_extended(_ds2)
        except Exception as _ae_exc:
            log.warning("Extended alert evaluation error", error=str(_ae_exc))

        # ── 19. Persist portfolio snapshot ────────────────────────────────
        await self._save_portfolio_snapshot()

        log.info(
            "Scan cycle complete",
            scan_id=scan_id,
            candidates=len(candidates),
            new_signals=len(new_signals),
            open_trades=self._portfolio.open_trades,
        )

    # ── Snapshot builder ───────────────────────────────────────────────────

    async def _build_snapshot(
        self, scan_id: str, now: datetime
    ) -> Optional[MarketSnapshot]:
        try:
            # Parallel fetches
            eth_spot_task = asyncio.create_task(self._price_client.get_eth_spot())
            dvol_task = asyncio.create_task(self._dvol_cache.get_snapshot())
            options_task = asyncio.create_task(self._client.get_option_summaries())
            ohlcv_task = asyncio.create_task(
                self._price_client.get_multi_resolution(["1h", "4h", "1d"])
            )

            eth_spot, dvol_snap, options, ohlcv_map = await asyncio.gather(
                eth_spot_task, dvol_task, options_task, ohlcv_task
            )

            return MarketSnapshot(
                scan_id=scan_id,
                timestamp=now,
                eth_spot=eth_spot,
                dvol_current=dvol_snap.current,
                dvol_rank_30d=dvol_snap.rank_30d,
                dvol_rank_90d=dvol_snap.rank_90d,
                realized_vol_20d=dvol_snap.current / 100.0,  # approx
                options=options,
                eth_ohlcv_1h=ohlcv_map.get("1h", []).candles,
                eth_ohlcv_4h=ohlcv_map.get("4h", []).candles,
                eth_ohlcv_1d=ohlcv_map.get("1d", []).candles,
            )
        except Exception as e:
            log.error("Failed to build snapshot", error=str(e))
            return None

    # ── Signal dispatch ────────────────────────────────────────────────────

    async def _dispatch_signal(self, signal: SignalOutput) -> None:
        """Save signal to DB, send to Telegram, track pending entry."""
        try:
            await self._db.save_signal(signal)
        except Exception as e:
            log.error("Failed to save signal to DB", signal_id=signal.signal_id, error=str(e))

        # ── Signal Ledger + Explainer (v8: public proof system) ───────────
        explanation: dict = {}
        try:
            from app.engine.signal_explainer import build_explanation
            from app.tracking.signal_ledger import get_ledger

            explanation = build_explanation(
                grade=signal.grade,
                score=signal.score,
                bias=getattr(signal, "bias", None),
                regime=getattr(signal, "regime", None),
                vol_regime=getattr(signal, "vol_regime", None),
                iv_rv_ratio=getattr(signal, "iv_rv_ratio", None),
                dvol_rank=getattr(signal, "dvol_rank_30d", None),
                mark_iv=getattr(signal, "mark_iv", None),
                entry_price=signal.entry_price,
                stop_loss=signal.stop_loss_price,
                strategy=signal.strategy,
                instrument=signal.instrument_name,
                eth_spot=getattr(signal, "eth_spot", 0) or 0,
                notes=getattr(signal, "notes", None),
            )

            direction = {"BULLISH": "LONG", "BEARISH": "SHORT"}.get(
                getattr(signal, "bias", ""), "NEUTRAL"
            )
            get_ledger().append(
                signal_id=signal.signal_id,
                asset="ETH",
                direction=direction,
                entry_price=signal.entry_price,
                target_price=signal.target_1_price,
                stop_loss=signal.stop_loss_price,
                confidence=signal.score,
                grade=signal.grade,
                reason=explanation.get("edge_summary", ""),
                volatility_reason=explanation.get("volatility_reason", ""),
                regime_reason=explanation.get("regime_reason", ""),
                risk_warning=explanation.get("risk_warning", ""),
                strategy=signal.strategy,
                instrument=signal.instrument_name,
                eth_spot=getattr(signal, "eth_spot", 0) or 0,
            )
            log.info("Signal recorded in public ledger", signal_id=signal.signal_id)
        except Exception as ledger_err:
            log.warning("Ledger record failed (non-fatal)", error=str(ledger_err))

        # ── AI Analysis (non-blocking, enhances Telegram message) ──────────
        ai_suffix = ""
        try:
            from app.ai.ai_signal_analyst import get_analyst
            analyst = get_analyst()
            if analyst.available:
                signal_dict = {
                    "signal_id":       signal.signal_id,
                    "instrument_name": signal.instrument_name,
                    "option_type":     signal.option_type,
                    "strike":          signal.strike,
                    "expiry_str":      signal.expiry_str,
                    "dte":             signal.dte,
                    "strategy":        signal.strategy,
                    "grade":           signal.grade,
                    "score":           signal.score,
                    "components":      signal.components,
                    "entry_price":     signal.entry_price,
                    "target_1_price":  signal.target_1_price,
                    "target_2_price":  signal.target_2_price,
                    "stop_loss_price": signal.stop_loss_price,
                    "risk_reward":     signal.risk_reward,
                    "unit_size_usd":   signal.unit_size_usd,
                    "bias":            signal.bias,
                    "regime":          signal.regime,
                    "vol_regime":      signal.vol_regime,
                    "iv_rv_ratio":     signal.iv_rv_ratio,
                    "dvol_rank_30d":   signal.dvol_rank_30d,
                    "mark_iv":         signal.mark_iv,
                    "put_call_skew":   signal.put_call_skew,
                    "eth_spot":        signal.eth_spot,
                    "notes":           signal.notes,
                }
                analysis = await analyst.analyse_signal(signal_dict)
                if analysis and not analysis.error:
                    ai_suffix = analyst.format_for_telegram(analysis)
                    log.info(
                        "AI analysis attached to signal",
                        signal_id=signal.signal_id,
                        provider=analysis.provider,
                        ai_confidence=analysis.ai_confidence,
                    )
        except Exception as ai_err:
            log.warning("AI analysis failed (non-fatal)", error=str(ai_err))

        sent = await self._telegram.send_signal(signal, ai_suffix=ai_suffix, explanation=explanation)
        if sent:
            self._daily_signal_count += 1

        # ── Store in AI memory ────────────────────────────────────────────
        try:
            from app.ai.ai_memory import get_memory
            ai_conf = None
            if "analysis" in dir() and analysis:
                ai_conf = getattr(analysis, "ai_confidence", None)
            get_memory().add_signal(
                signal_id    = signal.signal_id,
                instrument   = signal.instrument_name,
                grade        = signal.grade,
                score        = signal.score,
                strategy     = signal.strategy,
                bias         = signal.bias,
                regime       = signal.regime,
                eth_spot     = signal.eth_spot,
                entry_price  = signal.entry_price,
                ai_confidence = ai_conf,
            )
        except Exception as mem_err:
            log.debug("AI memory store failed", error=str(mem_err))

        # Feature 10: Webhook dispatcher
        await dispatch_webhook(signal)

        # Email notification for A+ / A grade signals
        try:
            from app.notifications.email_sender import send_signal_alert, is_email_configured
            if is_email_configured() and signal.grade in ("A+", "A"):
                send_signal_alert({
                    "grade":           signal.grade,
                    "score":           signal.score,
                    "instrument_name": signal.instrument_name,
                    "strategy":        signal.strategy,
                    "signal_id":       signal.signal_id,
                    "generated_at":    signal.generated_at.isoformat() if signal.generated_at else "",
                })
        except Exception as _email_exc:
            log.warning("Email signal alert failed", error=str(_email_exc))

        self._pending_entry[signal.instrument_name] = signal
        self._signal_counter += 1
        log.info("Signal dispatched", signal_id=signal.signal_id, grade=signal.grade)

    # ── Pending entry re-check ─────────────────────────────────────────────

    async def _recheck_pending_entries(
        self, snapshot: MarketSnapshot, now: datetime
    ) -> None:
        """
        Re-evaluate PENDING_ENTRY signals each scan.
        Activate or expire them based on current market vs validity window.
        """
        to_remove = []
        for instrument, signal in list(self._pending_entry.items()):
            # Check expiry
            if signal.valid_until and now > signal.valid_until:
                log.info("Signal expired (validity window)", signal_id=signal.signal_id)
                await self._db.update_signal_status(signal.signal_id, "EXPIRED")
                to_remove.append(instrument)
                continue

            # Check invalidation: ETH spot beyond invalidation level
            eth_spot = snapshot.eth_spot
            if signal.invalidation_spot_price > 0:
                is_call = signal.option_type == "call"
                invalidated = (
                    (is_call and eth_spot < signal.invalidation_spot_price) or
                    (not is_call and eth_spot > signal.invalidation_spot_price)
                )
                if invalidated:
                    log.info(
                        "Signal invalidated (spot beyond invalidation)",
                        signal_id=signal.signal_id,
                        spot=eth_spot,
                        invalidation=signal.invalidation_spot_price,
                    )
                    await self._db.update_signal_status(signal.signal_id, "CANCELLED")
                    to_remove.append(instrument)
                    continue

            # Simulate entry fill (paper mode only)
            if self._cfg.paper_mode:
                entry_fill = self._fill_engine.simulate_entry(signal)
                trade = self._fill_engine.build_trade(signal, entry_fill)
                await self._db.save_trade(trade, signal)
                self._active_trades[signal.signal_id] = trade
                self._active_signals[signal.signal_id] = signal
                await self._db.update_signal_status(signal.signal_id, "ACTIVE")

                # Update portfolio state
                self._portfolio.open_trades += 1
                if signal.option_type == "call":
                    self._portfolio.open_calls += 1
                else:
                    self._portfolio.open_puts += 1
                self._portfolio.daily_premium_spent_usd += signal.unit_size_usd

                to_remove.append(instrument)
                log.info("Signal activated (paper fill)", signal_id=signal.signal_id)

        for instrument in to_remove:
            self._pending_entry.pop(instrument, None)

    # ── Active trade monitoring ────────────────────────────────────────────

    async def _monitor_active_trades(
        self, snapshot: MarketSnapshot, now: datetime
    ) -> None:
        """Check exit conditions for all active paper trades."""
        for signal_id, trade in list(self._active_trades.items()):
            signal = self._active_signals.get(signal_id)
            if not signal:
                continue

            # Find current option price in snapshot
            current_opt = next(
                (o for o in snapshot.options if o.instrument_name == signal.instrument_name),
                None,
            )
            current_bid = current_opt.bid_price if current_opt else None
            current_ask = current_opt.ask_price if current_opt else None

            exit_type = self._check_exit_conditions(signal, snapshot.eth_spot, current_bid, now)
            if not exit_type:
                continue

            # Execute exit
            exit_fill = self._fill_engine.simulate_exit(
                signal=signal,
                entry_fill=trade.entry_fill,
                exit_type=exit_type,
                current_bid=current_bid,
            )

            is_partial = exit_type == "EXIT_T1"
            closed_trade = self._fill_engine.close_trade(trade, exit_fill, is_partial=is_partial)

            if not is_partial:
                outcome = label_trade(
                    trade=closed_trade,
                    entry_score=signal.score,
                    entry_grade=signal.grade,
                    exit_reason=exit_type,
                )
                await self._db.update_trade_outcome(outcome)
                await self._db.update_signal_status(signal_id, "CLOSED")

                # Update portfolio
                self._portfolio.open_trades = max(0, self._portfolio.open_trades - 1)
                if signal.option_type == "call":
                    self._portfolio.open_calls = max(0, self._portfolio.open_calls - 1)
                else:
                    self._portfolio.open_puts = max(0, self._portfolio.open_puts - 1)

                # Update loss streak
                if outcome.is_loss:
                    self._portfolio.loss_streak += 1
                else:
                    self._portfolio.loss_streak = 0

                # Stress block on consecutive losses
                if self._portfolio.loss_streak >= self._cfg.portfolio.loss_streak_threshold:
                    self._portfolio.stress_blocked = True
                    self._portfolio.stress_block_reason = (
                        f"{self._portfolio.loss_streak} consecutive losses"
                    )
                    await self._telegram.send_message(
                        f"🚫 *Stress block activated*: {self._portfolio.loss_streak} consecutive losses"
                    )

                del self._active_trades[signal_id]
                del self._active_signals[signal_id]

                # Feature 3: append to PnL equity curve
                trade_pnl = outcome.total_pnl_usd if hasattr(outcome, "total_pnl_usd") else 0.0
                self._cumulative_pnl += trade_pnl
                self._pnl_history.append({
                    "ts": utcnow().isoformat(),
                    "cumulative_pnl": round(self._cumulative_pnl, 2),
                    "trade_pnl": round(trade_pnl, 2),
                    "signal_id": signal_id,
                })

                await self._refresh_performance()

    def _check_exit_conditions(
        self,
        signal: SignalOutput,
        eth_spot: float,
        current_bid: Optional[float],
        now: datetime,
    ) -> Optional[str]:
        """Check if any exit condition is met. Returns exit_type or None."""
        bid = current_bid or signal.entry_price

        # Time stop
        if now >= signal.time_stop_dt:
            return "EXIT_TIME"

        # DTE exit
        if signal.max_dte_exit > 0 and signal.dte_int <= signal.max_dte_exit:
            return "EXIT_FORCED"

        # Stop loss
        if bid <= signal.stop_loss_price:
            return "EXIT_STOP"

        # Target 2 (full exit)
        if bid >= signal.target_2_price:
            return "EXIT_T2"

        # Target 1 (partial — only if no partial exit yet)
        if bid >= signal.target_1_price:
            trade = self._active_trades.get(signal.signal_id)
            if trade and trade.partial_exit_fill is None:
                return "EXIT_T1"

        # Invalidation check (ETH spot)
        if signal.invalidation_spot_price > 0:
            is_call = signal.option_type == "call"
            if is_call and eth_spot < signal.invalidation_spot_price:
                return "EXIT_FORCED"
            if not is_call and eth_spot > signal.invalidation_spot_price:
                return "EXIT_FORCED"

        return None

    # ── Performance refresh ────────────────────────────────────────────────

    async def _refresh_performance(self) -> None:
        """Recompute performance stats and save to DB."""
        closed = await self._db.get_closed_trades()
        if not closed:
            return

        from app.tracking.outcome_labeler import TradeOutcome
        from app.utils.time_utils import utcnow as _utcnow

        # Convert TradeRecord → TradeOutcome for tracker
        outcomes = []
        for t in closed:
            if not t.exit_dt:
                continue
            outcomes.append(TradeOutcome(
                signal_id=t.signal_id,
                instrument_name=t.instrument_name,
                outcome=t.outcome or "LOSS",
                exit_reason=t.exit_reason or "UNKNOWN",
                entry_price=t.entry_price,
                exit_price=t.exit_price or t.entry_price,
                pnl_usd=t.pnl_usd or 0.0,
                pnl_pct=t.pnl_pct or 0.0,
                partial_exit_price=t.partial_exit_price,
                partial_pnl_usd=t.partial_pnl_usd or 0.0,
                total_pnl_usd=t.total_pnl_usd or 0.0,
                total_pnl_pct=(t.pnl_pct or 0.0),
                entry_score=t.score or 0.0,
                entry_grade=t.grade or "FAIL",
                score_predicted_correctly=False,
                hold_duration_hours=t.hold_hours or 0.0,
                entry_dt=t.entry_dt,
                exit_dt=t.exit_dt,
            ))

        summary = self._perf_tracker.compute(outcomes, "all_time")
        await self._db.save_performance(summary)

        # Push to dashboard
        self._dashboard_state_performance = vars(summary)

    # ── Dashboard state ────────────────────────────────────────────────────

    def _update_dashboard_state(
        self,
        snapshot: Optional[MarketSnapshot] = None,
        event_blocked: bool = False,
        event_reason: Optional[str] = None,
        premium_state: Optional[dict] = None,
    ) -> None:
        recent_signals_raw = []
        for sig in list(self._active_signals.values())[-10:]:
            recent_signals_raw.append({
                "signal_id": sig.signal_id,
                "instrument_name": sig.instrument_name,
                "grade": sig.grade,
                "score": sig.score,
                "strategy": sig.strategy,
                "status": sig.status,
                "generated_at": sig.generated_at.isoformat() if sig.generated_at else "",
            })

        state = {
            "eth_spot": snapshot.eth_spot if snapshot else 0.0,
            "dvol_rank": snapshot.dvol_rank_30d if snapshot else 0.0,
            "dvol_current": snapshot.dvol_current if snapshot else 0.0,
            "last_scan": self._last_scan_dt.isoformat() if self._last_scan_dt else None,
            "event_risk_active": event_blocked,
            "event_risk_reason": event_reason,
            "recent_signals": recent_signals_raw,
            "portfolio": {
                "open_trades": self._portfolio.open_trades,
                "open_calls": self._portfolio.open_calls,
                "open_puts": self._portfolio.open_puts,
                "daily_premium": self._portfolio.daily_premium_spent_usd,
                "loss_streak": self._portfolio.loss_streak,
                "stress_blocked": self._portfolio.stress_blocked,
                "stress_reason": self._portfolio.stress_block_reason,
            },
            "performance": getattr(self, "_dashboard_state_performance", {}),
            "pnl_history": self._pnl_history,
            "premium": premium_state or getattr(self, "_last_premium_state", {}),
        }
        if premium_state:
            self._last_premium_state = premium_state
        set_dashboard_state(state)

    # ── Persistence helpers ────────────────────────────────────────────────

    async def _save_portfolio_snapshot(self) -> None:
        try:
            await self._db.save_portfolio_state(
                open_trades=self._portfolio.open_trades,
                open_calls=self._portfolio.open_calls,
                open_puts=self._portfolio.open_puts,
                daily_premium=self._portfolio.daily_premium_spent_usd,
                loss_streak=self._portfolio.loss_streak,
                stress_blocked=self._portfolio.stress_blocked,
                stress_reason=self._portfolio.stress_block_reason,
                total_pnl=getattr(self, "_dashboard_state_performance", {}).get("total_pnl_usd", 0.0),
                daily_signals=self._daily_signal_count,
            )
        except Exception as e:
            log.error("Failed to save portfolio snapshot", error=str(e))

    async def _restore_portfolio_state(self) -> None:
        try:
            rec = await self._db.get_latest_portfolio_state()
            if rec:
                self._portfolio.open_trades = rec.open_trades
                self._portfolio.open_calls = rec.open_calls
                self._portfolio.open_puts = rec.open_puts
                self._portfolio.daily_premium_spent_usd = rec.daily_premium_spent_usd
                self._portfolio.loss_streak = rec.loss_streak
                self._portfolio.stress_blocked = rec.stress_blocked
                self._portfolio.stress_block_reason = rec.stress_block_reason
                self._daily_signal_count = rec.daily_signals_sent
                log.info("Portfolio state restored from DB", open_trades=rec.open_trades)
        except Exception as e:
            log.warning("Could not restore portfolio state", error=str(e))
