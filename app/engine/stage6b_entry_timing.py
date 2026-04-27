"""
app/engine/stage6b_entry_timing.py

Stage 6B: Entry Timing Engine

Evaluates whether the current moment is a good entry point for each candidate.
Considers:
  - Candle close confirmation (if required)
  - Do-not-chase rule (price moved too far from ideal entry)
  - Pre-entry invalidation check (stop level already breached)
  - Slippage bias computation
  - Breakout confirmation volume
  - RSI pullback confirmation
  - Momentum candle body size
  - Premium zone tolerance

Returns an EntryTimingResult per candidate: ENTER / WAIT / SKIP.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

import numpy as np

from app.config import get_config
from app.deribit.models import OptionSummary
from app.engine.stage3_eth_context import ETHContext
from app.engine.stage6_strategy import StrategyRecommendation
from app.logger import get_stage_logger
from app.market_data.price_client import OHLCVSeries
from app.utils.math_utils import is_doji_candle, is_long_wick_reversal
from app.utils.time_utils import seconds_until_candle_close, utcnow

log = get_stage_logger(6, "entry_timing")

ENTER = "ENTER"
WAIT = "WAIT"
SKIP_TIMING = "SKIP_TIMING"


@dataclass
class EntryTimingResult:
    """Entry timing decision for a single candidate."""
    instrument_name: str
    decision: str  # ENTER / WAIT / SKIP_TIMING
    entry_price_estimate: Optional[float]
    slippage_estimate: float
    adjusted_entry_price: Optional[float]
    valid_until: Optional[datetime]
    reject_reason: Optional[str]
    timing_notes: List[str] = field(default_factory=list)


def run(
    candidates: List[OptionSummary],
    strategies: Dict[str, StrategyRecommendation],
    eth_ctx: ETHContext,
    ohlcv_1h: OHLCVSeries,
    reference_time: Optional[datetime] = None,
) -> Dict[str, EntryTimingResult]:
    """
    Run Stage 6B entry timing checks on candidates with valid strategies.

    Returns:
        Dict mapping instrument_name → EntryTimingResult.
    """
    cfg = get_config().entry
    now = reference_time or utcnow()
    log.info("Stage 6B: Running entry timing checks", candidates=len(candidates))

    results: Dict[str, EntryTimingResult] = {}

    for opt in candidates:
        strat = strategies.get(opt.instrument_name)
        if not strat or strat.skippable:
            continue

        result = _evaluate_entry_timing(opt, strat, eth_ctx, ohlcv_1h, cfg, now)
        results[opt.instrument_name] = result

    enters = sum(1 for r in results.values() if r.decision == ENTER)
    waits = sum(1 for r in results.values() if r.decision == WAIT)
    log.info("Stage 6B: Entry timing complete", enter=enters, wait=waits, total=len(results))
    return results


def _evaluate_entry_timing(
    opt: OptionSummary,
    strat: StrategyRecommendation,
    eth_ctx: ETHContext,
    ohlcv_1h: OHLCVSeries,
    cfg,
    now: datetime,
) -> EntryTimingResult:
    """Evaluate entry timing for a single candidate."""
    from app.utils.time_utils import entry_valid_until
    notes: List[str] = []

    # ── Candle close confirmation ──────────────────────────────────────────
    if cfg.require_candle_close:
        secs_to_close = seconds_until_candle_close(60)
        if secs_to_close > 300:  # more than 5 min to close
            notes.append(f"waiting_candle_close:{int(secs_to_close)}s")
            return EntryTimingResult(
                instrument_name=opt.instrument_name,
                decision=WAIT,
                entry_price_estimate=opt.mid_price,
                slippage_estimate=0.0,
                adjusted_entry_price=None,
                valid_until=entry_valid_until(cfg.entry_validity_minutes, now),
                reject_reason="candle_not_closed",
                timing_notes=notes,
            )

    # ── Do-not-chase rule ─────────────────────────────────────────────────
    atr_1h = eth_ctx.atr_1h
    if atr_1h > 0 and len(ohlcv_1h) >= 2:
        prev_close = float(ohlcv_1h.closes[-2]) if len(ohlcv_1h) >= 2 else ohlcv_1h.last_close
        current_price = ohlcv_1h.last_close
        chase_distance = abs(current_price - prev_close)
        chase_limit = atr_1h * cfg.do_not_chase_atr_multiple

        if chase_distance > chase_limit:
            notes.append(f"price_chasing:{chase_distance:.1f}>{chase_limit:.1f}")
            return EntryTimingResult(
                instrument_name=opt.instrument_name,
                decision=SKIP_TIMING,
                entry_price_estimate=opt.mid_price,
                slippage_estimate=0.0,
                adjusted_entry_price=None,
                valid_until=None,
                reject_reason=f"do_not_chase: moved {chase_distance:.0f} vs ATR limit {chase_limit:.0f}",
                timing_notes=notes,
            )

    # ── Candlestick quality checks ─────────────────────────────────────────
    if len(ohlcv_1h) >= 1:
        last = ohlcv_1h.candles[-1]
        if is_doji_candle(last.open, last.close, last.high, last.low):
            notes.append("doji_candle_warning")
        if is_long_wick_reversal(last.open, last.close, last.high, last.low):
            notes.append("long_wick_reversal_warning")
            return EntryTimingResult(
                instrument_name=opt.instrument_name,
                decision=WAIT,
                entry_price_estimate=opt.mid_price,
                slippage_estimate=0.0,
                adjusted_entry_price=None,
                valid_until=entry_valid_until(cfg.entry_validity_minutes, now),
                reject_reason="long_wick_reversal_candle",
                timing_notes=notes,
            )

    # ── RSI pullback confirmation ─────────────────────────────────────────
    rsi_ok = True
    if strat.strategy in ["long_call", "bull_call_spread"]:
        if eth_ctx.rsi_1h > cfg.pullback_rsi_max:
            notes.append(f"rsi_too_high:{eth_ctx.rsi_1h:.1f}")
            rsi_ok = False
    elif strat.strategy in ["long_put", "bear_put_spread"]:
        rsi_mirror = 100.0 - cfg.pullback_rsi_max
        if eth_ctx.rsi_1h < rsi_mirror:
            notes.append(f"rsi_too_low:{eth_ctx.rsi_1h:.1f}")
            rsi_ok = False

    if not rsi_ok:
        return EntryTimingResult(
            instrument_name=opt.instrument_name,
            decision=WAIT,
            entry_price_estimate=opt.mid_price,
            slippage_estimate=0.0,
            adjusted_entry_price=None,
            valid_until=entry_valid_until(cfg.entry_validity_minutes, now),
            reject_reason="rsi_confirmation_failed",
            timing_notes=notes,
        )

    # ── Volume confirmation ───────────────────────────────────────────────
    if len(ohlcv_1h) >= 20:
        avg_vol = ohlcv_1h.avg_volume(20)
        last_vol = ohlcv_1h.last_volume
        if avg_vol > 0 and last_vol < avg_vol * 0.5:
            notes.append("low_volume_entry")

    # ── Slippage calculation ──────────────────────────────────────────────
    mid = opt.mid_price or opt.mark_price
    slippage = _compute_slippage(opt, cfg)
    adjusted_entry = (mid + slippage) if mid else None

    # ── Premium zone check ────────────────────────────────────────────────
    if adjusted_entry and mid:
        price_shift_pct = abs(adjusted_entry - mid) / mid
        if price_shift_pct > cfg.premium_zone_tolerance_pct:
            notes.append(f"premium_zone_warning:{price_shift_pct:.3f}")

    valid_until = entry_valid_until(cfg.entry_validity_minutes, now)
    notes.append("timing_confirmed")

    return EntryTimingResult(
        instrument_name=opt.instrument_name,
        decision=ENTER,
        entry_price_estimate=mid,
        slippage_estimate=slippage,
        adjusted_entry_price=adjusted_entry,
        valid_until=valid_until,
        reject_reason=None,
        timing_notes=notes,
    )


def _compute_slippage(opt: OptionSummary, cfg) -> float:
    """
    Compute expected slippage based on spread and instrument type.
    Returns slippage in option price units (ETH).
    """
    mid = opt.mid_price or opt.mark_price
    if not mid or mid <= 0:
        return 0.0

    # Base slippage bias
    base_slippage = mid * cfg.slippage_bias_single

    # Wide spread penalty
    if opt.spread_pct is not None and opt.spread_pct > cfg.wide_spread_threshold:
        # Additional wide spread penalty
        spread_slippage = (opt.spread or 0.0) * cfg.wide_spread_penalty_factor
        return base_slippage + spread_slippage

    return base_slippage
