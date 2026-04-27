"""
app/engine/stage8_exit_plan.py

Stage 8: Exit Plan Generator

For each confirmed signal, generates a complete exit plan including:
  - Target 1 (partial exit: 50% of position)
  - Target 2 (full exit)
  - Stop loss price
  - Time stop (DTE-based)
  - IV crush exit trigger
  - Spread deterioration exit trigger
  - Invalidation level (ETH spot price that cancels the thesis)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

from app.config import get_config
from app.deribit.models import OptionSummary
from app.engine.stage3_eth_context import ETHContext
from app.engine.stage6b_entry_timing import EntryTimingResult
from app.engine.stage7_scoring import ScoringResult
from app.logger import get_stage_logger
from app.utils.time_utils import time_stop_datetime, utcnow

log = get_stage_logger(8, "exit_plan")


@dataclass
class ExitPlan:
    """Complete exit plan for a single signal."""
    instrument_name: str
    entry_price: float
    target_1_price: float       # partial exit (50% of position)
    target_2_price: float       # full exit
    stop_loss_price: float
    time_stop_dt: datetime
    iv_crush_exit_dvol_pct: float  # exit if DVOL drops by this % after entry
    spread_deterioration_multiplier: float
    invalidation_spot_price: float   # ETH spot price that invalidates the trade
    partial_exit_size_pct: float     # fraction of position to exit at Target 1
    max_dte_exit: int                # exit if DTE falls below this
    notes: List[str] = field(default_factory=list)

    @property
    def risk_reward_ratio(self) -> float:
        """Risk-reward to Target 2."""
        risk = self.entry_price - self.stop_loss_price
        reward = self.target_2_price - self.entry_price
        if risk <= 0:
            return 0.0
        return reward / risk

    @property
    def risk_reward_t1(self) -> float:
        """Risk-reward to Target 1."""
        risk = self.entry_price - self.stop_loss_price
        reward = self.target_1_price - self.entry_price
        if risk <= 0:
            return 0.0
        return reward / risk


def run(
    candidates: List[OptionSummary],
    scoring_results: Dict[str, ScoringResult],
    timing_results: Dict[str, EntryTimingResult],
    eth_ctx: ETHContext,
    reference_time: Optional[datetime] = None,
) -> Dict[str, ExitPlan]:
    """
    Run Stage 8 exit plan generation for confirmed signals.

    Returns:
        Dict mapping instrument_name → ExitPlan.
    """
    cfg = get_config().exits
    now = reference_time or utcnow()
    log.info("Stage 8: Generating exit plans")

    results: Dict[str, ExitPlan] = {}

    for opt in candidates:
        scoring = scoring_results.get(opt.instrument_name)
        timing = timing_results.get(opt.instrument_name)

        if not scoring or not scoring.is_signal:
            continue
        if not timing or timing.decision != "ENTER":
            continue

        entry_price = timing.adjusted_entry_price or timing.entry_price_estimate or opt.mid_price or opt.mark_price
        if not entry_price or entry_price <= 0:
            log.warning("Cannot generate exit plan: no entry price", instrument=opt.instrument_name)
            continue

        plan = _build_exit_plan(opt, entry_price, eth_ctx, cfg, now)
        results[opt.instrument_name] = plan

        log.debug(
            "Exit plan generated",
            instrument=opt.instrument_name,
            entry=round(entry_price, 4),
            t1=round(plan.target_1_price, 4),
            t2=round(plan.target_2_price, 4),
            sl=round(plan.stop_loss_price, 4),
            rr=round(plan.risk_reward_ratio, 2),
        )

    log.info("Stage 8: Exit plans generated", count=len(results))
    return results


def _build_exit_plan(
    opt: OptionSummary,
    entry_price: float,
    eth_ctx: ETHContext,
    cfg,
    now: datetime,
) -> ExitPlan:
    """Build a complete exit plan for a single option."""
    notes: List[str] = []

    # Target prices (as multiples of entry price for long options)
    t1_price = entry_price * (1.0 + cfg.target_1_gain_pct)
    t2_price = entry_price * (1.0 + cfg.target_2_gain_pct)
    stop_price = entry_price * (1.0 - cfg.max_loss_pct)

    # Time stop: based on DTE at entry
    dte_at_entry = opt.dte_int
    time_stop = time_stop_datetime(now, dte_at_entry, cfg.time_stop_dte_fraction)

    # Invalidation level: ETH spot price that cancels directional thesis
    spot = opt.underlying_price or 0.0
    atr_1h = eth_ctx.atr_1h or 0.0
    is_call = opt.option_type == "call"

    if spot > 0 and atr_1h > 0:
        if is_call:
            # For calls: invalidated if spot drops below recent support
            invalidation_spot = spot - (atr_1h * cfg.invalidation_atr_multiple)
        else:
            # For puts: invalidated if spot breaks above recent resistance
            invalidation_spot = spot + (atr_1h * cfg.invalidation_atr_multiple)
    elif spot > 0:
        # Fallback: ±3% of spot
        pct = 0.03
        invalidation_spot = spot * (1 - pct) if is_call else spot * (1 + pct)
    else:
        invalidation_spot = 0.0

    # DTE-based forced exit
    max_dte_exit = cfg.expiry_forced_exit_dte

    return ExitPlan(
        instrument_name=opt.instrument_name,
        entry_price=entry_price,
        target_1_price=t1_price,
        target_2_price=t2_price,
        stop_loss_price=stop_price,
        time_stop_dt=time_stop,
        iv_crush_exit_dvol_pct=cfg.iv_crush_dvol_drop_pct,
        spread_deterioration_multiplier=cfg.spread_deterioration_multiplier,
        invalidation_spot_price=invalidation_spot,
        partial_exit_size_pct=cfg.partial_exit_size_pct,
        max_dte_exit=max_dte_exit,
        notes=notes,
    )
