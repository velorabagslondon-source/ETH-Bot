"""
app/engine/stage10_signal_gate.py

Stage 10: Signal Gate

Final gate that assembles Signal objects from all prior stage outputs.
Enforces:
  - Daily signal limit
  - Grade minimum
  - De-duplication (same expiry/strike already in active signals)
  - Final signal object construction

Outputs SignalOutput objects ready for Telegram dispatch and DB storage.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Set

from app.config import get_config
from app.deribit.models import OptionSummary
from app.engine.stage6_strategy import StrategyRecommendation
from app.engine.stage6b_entry_timing import EntryTimingResult
from app.engine.stage7_scoring import ScoringResult
from app.engine.stage8_exit_plan import ExitPlan
from app.engine.stage9_portfolio import PortfolioClearanceResult
from app.logger import get_stage_logger
from app.utils.time_utils import generate_signal_id, utcnow

log = get_stage_logger(10, "signal_gate")


@dataclass
class SignalOutput:
    """
    Final assembled signal ready for dispatch and storage.
    This is the canonical signal object used throughout the rest of the system.
    """
    signal_id: str
    instrument_name: str
    option_type: str          # call / put
    strike: float
    expiry_str: str
    dte: float
    dte_int: int

    strategy: str
    grade: str
    score: float
    components: dict

    entry_price: float
    adjusted_entry_price: float
    slippage_estimate: float
    unit_size_usd: float

    target_1_price: float
    target_2_price: float
    stop_loss_price: float
    time_stop_dt: datetime
    invalidation_spot_price: float
    partial_exit_size_pct: float
    max_dte_exit: int

    bias: str
    regime: str
    vol_regime: str
    iv_rv_ratio: float
    dvol_rank_30d: float
    mark_iv: Optional[float]
    realized_vol: Optional[float]
    put_call_skew: float

    eth_spot: float
    moneyness: Optional[float]

    generated_at: datetime
    valid_until: Optional[datetime]

    notes: List[str] = field(default_factory=list)
    status: str = "PENDING_ENTRY"  # PENDING_ENTRY / ACTIVE / CLOSED / EXPIRED / CANCELLED

    @property
    def risk_reward(self) -> float:
        risk = self.entry_price - self.stop_loss_price
        reward = self.target_2_price - self.entry_price
        if risk <= 0:
            return 0.0
        return round(reward / risk, 2)


def run(
    candidates: List[OptionSummary],
    scoring_results: Dict[str, ScoringResult],
    strategy_results: Dict[str, StrategyRecommendation],
    timing_results: Dict[str, EntryTimingResult],
    exit_plans: Dict[str, ExitPlan],
    portfolio_results: Dict[str, PortfolioClearanceResult],
    eth_spot: float,
    bias: str,
    regime: str,
    dvol_rank_30d: float,
    vol_contexts: dict,
    daily_signal_count: int = 0,
    active_instrument_names: Optional[Set[str]] = None,
    signal_counter: int = 1,
    reference_time: Optional[datetime] = None,
    # PREMIUM F3: Dynamic frequency controller overrides
    _override_a_plus: Optional[float] = None,
    _override_a: Optional[float] = None,
    _override_b: Optional[float] = None,
    _override_max_daily: Optional[int] = None,
    _override_send_b: Optional[bool] = None,
) -> List[SignalOutput]:
    """
    Run Stage 10 signal gate and assemble final signals.

    Returns:
        List of SignalOutput objects (may be empty if no signals pass).
    """
    cfg = get_config()
    gate = cfg.gate
    now = reference_time or utcnow()
    active_names = active_instrument_names or set()

    # PREMIUM F3: Apply dynamic threshold overrides from frequency controller
    effective_a_plus    = _override_a_plus    if _override_a_plus    is not None else gate.score_threshold_a_plus
    effective_a         = _override_a         if _override_a         is not None else gate.score_threshold_a
    effective_b         = _override_b         if _override_b         is not None else gate.score_threshold_b
    effective_max_daily = _override_max_daily if _override_max_daily is not None else gate.max_daily_signals
    effective_send_b    = _override_send_b    if _override_send_b    is not None else gate.send_b_grade

    log.info(
        "Stage 10: Signal gate running",
        daily_count=daily_signal_count,
        max_daily=effective_max_daily,
        a_plus=effective_a_plus,
        send_b=effective_send_b,
        premium_overrides_active=(_override_a_plus is not None),
    )

    if daily_signal_count >= effective_max_daily:
        log.warning("Daily signal limit reached", limit=effective_max_daily)
        return []

    signals: List[SignalOutput] = []
    remaining_capacity = effective_max_daily - daily_signal_count

    # Sort candidates by score descending
    # PREMIUM F3: Re-evaluate is_signal using effective (potentially relaxed) thresholds
    def _effective_is_signal(sr: ScoringResult) -> bool:
        score = sr.total_score
        if score >= effective_a_plus:
            return True
        elif score >= effective_a:
            return True
        elif score >= effective_b and effective_send_b:
            return True
        return False

    scored_candidates = [
        (opt, scoring_results[opt.instrument_name])
        for opt in candidates
        if opt.instrument_name in scoring_results
        and _effective_is_signal(scoring_results[opt.instrument_name])
    ]
    scored_candidates.sort(key=lambda x: x[1].total_score, reverse=True)

    counter = signal_counter
    for opt, sr in scored_candidates:
        if len(signals) >= remaining_capacity:
            break

        # Grade gate
        if not effective_send_b and sr.grade == "B":
            log.debug("B-grade signal filtered by gate config", instrument=opt.instrument_name)
            continue

        # De-duplication: skip if instrument already active
        if opt.instrument_name in active_names:
            log.debug("Duplicate instrument skipped", instrument=opt.instrument_name)
            continue

        # Gather all stage results
        strat = strategy_results.get(opt.instrument_name)
        timing = timing_results.get(opt.instrument_name)
        exit_plan = exit_plans.get(opt.instrument_name)
        portfolio = portfolio_results.get(opt.instrument_name)

        if not all([strat, timing, exit_plan, portfolio]):
            continue
        if not portfolio.cleared:
            continue
        if timing.decision != "ENTER":
            continue

        entry = timing.adjusted_entry_price or timing.entry_price_estimate or opt.mid_price or opt.mark_price
        if not entry:
            continue

        vc = vol_contexts.get(opt.instrument_name)

        signal_id = generate_signal_id(counter, now)
        counter += 1

        all_notes = list(sr.notes)
        if strat.notes:
            all_notes.extend(strat.notes)
        if portfolio.notes:
            all_notes.extend(portfolio.notes)
        if timing.timing_notes:
            all_notes.extend(timing.timing_notes)

        from app.utils.time_utils import expiry_date_str
        signal = SignalOutput(
            signal_id=signal_id,
            instrument_name=opt.instrument_name,
            option_type=opt.option_type,
            strike=opt.strike,
            expiry_str=expiry_date_str(opt.expiry_dt),
            dte=opt.dte,
            dte_int=opt.dte_int,
            strategy=strat.strategy,
            grade=sr.grade,
            score=sr.total_score,
            components=sr.components.to_dict(),
            entry_price=entry,
            adjusted_entry_price=timing.adjusted_entry_price or entry,
            slippage_estimate=timing.slippage_estimate,
            unit_size_usd=portfolio.unit_size_usd,
            target_1_price=exit_plan.target_1_price,
            target_2_price=exit_plan.target_2_price,
            stop_loss_price=exit_plan.stop_loss_price,
            time_stop_dt=exit_plan.time_stop_dt,
            invalidation_spot_price=exit_plan.invalidation_spot_price,
            partial_exit_size_pct=exit_plan.partial_exit_size_pct,
            max_dte_exit=exit_plan.max_dte_exit,
            bias=bias,
            regime=regime,
            vol_regime=vc.vol_regime if vc else "UNKNOWN",
            iv_rv_ratio=vc.iv_rv_ratio if vc else 0.0,
            dvol_rank_30d=dvol_rank_30d,
            mark_iv=opt.mark_iv,
            realized_vol=vc.realized_vol if vc else None,
            put_call_skew=vc.put_call_skew if vc else 0.0,
            eth_spot=eth_spot,
            moneyness=opt.moneyness,
            generated_at=now,
            valid_until=timing.valid_until,
            notes=list(set(all_notes)),
            status="PENDING_ENTRY",
        )
        signals.append(signal)

        log.info(
            "Signal PASSED gate",
            signal_id=signal_id,
            instrument=opt.instrument_name,
            grade=sr.grade,
            score=round(sr.total_score, 2),
            strategy=strat.strategy,
        )

    log.info("Stage 10: Gate complete", signals_issued=len(signals))
    return signals
