"""
app/tracking/outcome_labeler.py

Outcome Labeler

Labels closed trades with structured outcome metadata:
  - WIN / LOSS / BREAKEVEN
  - Exit reason classification
  - Score accuracy evaluation (did the score predict the outcome?)
  - Partial exit handling
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from app.logger import get_logger
from app.tracking.paper_fill_engine import PaperTrade
from app.utils.time_utils import utcnow

log = get_logger("outcome_labeler")


@dataclass
class TradeOutcome:
    """Structured outcome for a closed trade."""
    signal_id: str
    instrument_name: str
    outcome: str                # WIN / LOSS / BREAKEVEN
    exit_reason: str            # TARGET_1 / TARGET_2 / STOP_LOSS / TIME_STOP / IV_CRUSH / FORCED / MANUAL
    entry_price: float
    exit_price: float
    pnl_usd: float
    pnl_pct: float
    partial_exit_price: Optional[float]
    partial_pnl_usd: float
    total_pnl_usd: float        # full PnL including partial
    total_pnl_pct: float
    entry_score: float          # score at signal generation
    entry_grade: str
    score_predicted_correctly: bool  # did high score → win?
    hold_duration_hours: float
    entry_dt: datetime
    exit_dt: datetime
    notes: List[str] = field(default_factory=list)

    @property
    def is_win(self) -> bool:
        return self.outcome == "WIN"

    @property
    def is_loss(self) -> bool:
        return self.outcome == "LOSS"


def label_trade(
    trade: PaperTrade,
    entry_score: float,
    entry_grade: str,
    exit_reason: str,
) -> TradeOutcome:
    """
    Label a closed paper trade with outcome metadata.

    Args:
        trade:        Closed PaperTrade object.
        entry_score:  Score at time of signal generation.
        entry_grade:  Grade at time of signal generation (A+/A/B).
        exit_reason:  How the trade was closed.

    Returns:
        TradeOutcome with full metadata.
    """
    entry_fill = trade.entry_fill
    exit_fill = trade.exit_fill
    partial_fill = trade.partial_exit_fill

    if not exit_fill:
        log.error("Cannot label trade without exit fill", signal_id=trade.signal_id)
        raise ValueError(f"Trade {trade.signal_id} has no exit fill")

    entry_dt = entry_fill.filled_at
    exit_dt = exit_fill.filled_at
    hold_hours = (exit_dt - entry_dt).total_seconds() / 3600.0

    # Compute full PnL including partial exit
    main_pnl = trade.pnl_usd
    partial_pnl = 0.0
    partial_exit_price = None

    if partial_fill:
        partial_exit_price = partial_fill.fill_price
        partial_pnl_ratio = (partial_fill.fill_price - entry_fill.fill_price) / max(entry_fill.fill_price, 1e-10)
        partial_pnl = partial_pnl_ratio * partial_fill.fill_value_usd

    total_pnl = main_pnl + partial_pnl
    total_pnl_pct = (exit_fill.fill_price - entry_fill.fill_price) / max(entry_fill.fill_price, 1e-10) * 100.0

    # Outcome classification
    if total_pnl > 0.5:
        outcome = "WIN"
    elif total_pnl < -0.5:
        outcome = "LOSS"
    else:
        outcome = "BREAKEVEN"

    # Did the score predict correctly?
    high_confidence = entry_score >= 83.0  # A or A+ threshold
    score_correct = (high_confidence and outcome == "WIN") or (not high_confidence and outcome == "LOSS")

    outcome_obj = TradeOutcome(
        signal_id=trade.signal_id,
        instrument_name=trade.instrument_name,
        outcome=outcome,
        exit_reason=exit_reason,
        entry_price=entry_fill.fill_price,
        exit_price=exit_fill.fill_price,
        pnl_usd=main_pnl,
        pnl_pct=trade.pnl_pct,
        partial_exit_price=partial_exit_price,
        partial_pnl_usd=partial_pnl,
        total_pnl_usd=total_pnl,
        total_pnl_pct=total_pnl_pct,
        entry_score=entry_score,
        entry_grade=entry_grade,
        score_predicted_correctly=score_correct,
        hold_duration_hours=hold_hours,
        entry_dt=entry_dt,
        exit_dt=exit_dt,
    )

    log.info(
        "Trade outcome labeled",
        signal_id=trade.signal_id,
        outcome=outcome,
        exit_reason=exit_reason,
        total_pnl_usd=round(total_pnl, 2),
        hold_hours=round(hold_hours, 1),
        score=entry_score,
        grade=entry_grade,
        score_correct=score_correct,
    )

    return outcome_obj
