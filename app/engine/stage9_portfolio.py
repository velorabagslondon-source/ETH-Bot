"""
app/engine/stage9_portfolio.py

Stage 9: Portfolio Clearance Engine

Checks portfolio-level constraints before a signal is issued:
  - Max concurrent trades
  - Max same-direction exposure
  - Daily premium risk budget
  - Loss streak cooldown
  - Active stress block
  - Unit size calculation

Returns a PortfolioClearanceResult per candidate: CLEARED / BLOCKED.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

from app.config import get_config
from app.deribit.models import OptionSummary
from app.engine.stage7_scoring import ScoringResult
from app.engine.stage8_exit_plan import ExitPlan
from app.logger import get_stage_logger
from app.utils.time_utils import utcnow

log = get_stage_logger(9, "portfolio")


@dataclass
class PortfolioState:
    """Current portfolio state passed in from the orchestrator."""
    open_trades: int = 0
    open_calls: int = 0
    open_puts: int = 0
    daily_premium_spent_usd: float = 0.0
    loss_streak: int = 0
    stress_blocked: bool = False
    stress_block_reason: Optional[str] = None
    last_trade_dt: Optional[datetime] = None


@dataclass
class PortfolioClearanceResult:
    """Portfolio clearance result for one candidate."""
    instrument_name: str
    cleared: bool
    block_reason: Optional[str]
    unit_size_usd: float
    clearance_score_bonus: float  # fed back to Stage 7 as portfolio_clearance component
    notes: List[str] = field(default_factory=list)


def run(
    candidates: List[OptionSummary],
    scoring_results: Dict[str, ScoringResult],
    exit_plans: Dict[str, ExitPlan],
    portfolio_state: PortfolioState,
) -> Dict[str, PortfolioClearanceResult]:
    """
    Run Stage 9 portfolio clearance on confirmed signal candidates.

    Returns:
        Dict mapping instrument_name → PortfolioClearanceResult.
    """
    cfg = get_config().portfolio
    log.info(
        "Stage 9: Portfolio clearance checks",
        open_trades=portfolio_state.open_trades,
        daily_spent=portfolio_state.daily_premium_spent_usd,
        loss_streak=portfolio_state.loss_streak,
    )

    results: Dict[str, PortfolioClearanceResult] = {}

    # Hard portfolio-level blocks first
    if portfolio_state.stress_blocked:
        log.warning("Portfolio stress block active", reason=portfolio_state.stress_block_reason)
        for opt in candidates:
            if scoring_results.get(opt.instrument_name, ScoringResult(
                instrument_name=opt.instrument_name, total_score=0, grade="FAIL",
                components=None, is_signal=False  # type: ignore
            )).is_signal:
                results[opt.instrument_name] = PortfolioClearanceResult(
                    instrument_name=opt.instrument_name,
                    cleared=False,
                    block_reason=f"Stress block: {portfolio_state.stress_block_reason}",
                    unit_size_usd=0.0,
                    clearance_score_bonus=0.0,
                )
        return results

    if portfolio_state.loss_streak >= cfg.loss_streak_threshold:
        log.warning("Loss streak block active", streak=portfolio_state.loss_streak)
        for opt in candidates:
            sr = scoring_results.get(opt.instrument_name)
            if sr and sr.is_signal:
                results[opt.instrument_name] = PortfolioClearanceResult(
                    instrument_name=opt.instrument_name,
                    cleared=False,
                    block_reason=f"Loss streak: {portfolio_state.loss_streak} consecutive losses",
                    unit_size_usd=0.0,
                    clearance_score_bonus=0.0,
                )
        return results

    # Per-candidate checks
    for opt in candidates:
        sr = scoring_results.get(opt.instrument_name)
        if not sr or not sr.is_signal:
            continue

        result = _check_candidate(opt, sr, portfolio_state, cfg)
        results[opt.instrument_name] = result

    cleared = sum(1 for r in results.values() if r.cleared)
    blocked = sum(1 for r in results.values() if not r.cleared)
    log.info("Stage 9: Portfolio clearance done", cleared=cleared, blocked=blocked)
    return results


def _check_candidate(
    opt: OptionSummary,
    sr: ScoringResult,
    state: PortfolioState,
    cfg,
) -> PortfolioClearanceResult:
    notes: List[str] = []

    # Max concurrent trades
    if state.open_trades >= cfg.max_concurrent_trades:
        return PortfolioClearanceResult(
            instrument_name=opt.instrument_name,
            cleared=False,
            block_reason=f"Max concurrent trades reached: {state.open_trades}/{cfg.max_concurrent_trades}",
            unit_size_usd=0.0,
            clearance_score_bonus=0.0,
        )

    # Max same-direction exposure
    is_call = opt.option_type == "call"
    if is_call and state.open_calls >= cfg.max_same_direction_exposure:
        return PortfolioClearanceResult(
            instrument_name=opt.instrument_name,
            cleared=False,
            block_reason=f"Max call exposure reached: {state.open_calls}/{cfg.max_same_direction_exposure}",
            unit_size_usd=0.0,
            clearance_score_bonus=0.0,
        )
    if not is_call and state.open_puts >= cfg.max_same_direction_exposure:
        return PortfolioClearanceResult(
            instrument_name=opt.instrument_name,
            cleared=False,
            block_reason=f"Max put exposure reached: {state.open_puts}/{cfg.max_same_direction_exposure}",
            unit_size_usd=0.0,
            clearance_score_bonus=0.0,
        )

    # Unit size calculation
    unit_size = cfg.unit_size_usd

    # Daily premium budget check
    if state.daily_premium_spent_usd + unit_size > cfg.max_daily_premium_risk_usd:
        remaining = cfg.max_daily_premium_risk_usd - state.daily_premium_spent_usd
        if remaining < unit_size * 0.5:
            return PortfolioClearanceResult(
                instrument_name=opt.instrument_name,
                cleared=False,
                block_reason=f"Daily budget nearly exhausted: ${remaining:.0f} remaining",
                unit_size_usd=0.0,
                clearance_score_bonus=0.0,
            )
        unit_size = remaining
        notes.append(f"reduced_unit_size_budget:{unit_size:.0f}")

    # Clearance bonus: more room in portfolio = higher bonus
    capacity_used = state.open_trades / max(cfg.max_concurrent_trades, 1)
    clearance_bonus = (1.0 - capacity_used) * get_config().scoring.portfolio_clearance
    notes.append("portfolio_cleared")

    return PortfolioClearanceResult(
        instrument_name=opt.instrument_name,
        cleared=True,
        block_reason=None,
        unit_size_usd=unit_size,
        clearance_score_bonus=clearance_bonus,
        notes=notes,
    )
