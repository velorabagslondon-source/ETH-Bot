"""
app/tracking/performance_tracker.py

Performance Tracker

Computes aggregate performance statistics from trade outcomes:
  - Win rate (by count and by grade)
  - PnL metrics (total, average, best/worst)
  - Profit factor
  - Max drawdown
  - Expectancy per trade
  - Rolling performance windows (7d, 30d, all-time)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import numpy as np

from app.logger import get_logger
from app.tracking.outcome_labeler import TradeOutcome
from app.utils.math_utils import max_drawdown, profit_factor
from app.utils.time_utils import utcnow

log = get_logger("performance")


@dataclass
class PerformanceSummary:
    """Aggregate performance statistics."""
    total_trades: int
    wins: int
    losses: int
    breakevens: int
    win_rate: float           # wins / (wins + losses)
    total_pnl_usd: float
    avg_win_usd: float
    avg_loss_usd: float
    best_trade_usd: float
    worst_trade_usd: float
    profit_factor: float
    max_drawdown_usd: float
    expectancy_usd: float     # (win_rate * avg_win) - (loss_rate * avg_loss)
    avg_hold_hours: float
    score_accuracy: float     # % of high-score trades that were wins
    by_grade: Dict[str, dict]
    window_label: str         # "7d" / "30d" / "all_time"
    computed_at: datetime = field(default_factory=utcnow)


class PerformanceTracker:
    """
    Computes performance statistics from a list of TradeOutcome objects.
    Stateless — call compute() with any list of outcomes.
    """

    def compute(
        self,
        outcomes: List[TradeOutcome],
        window_label: str = "all_time",
    ) -> PerformanceSummary:
        """
        Compute performance summary from a list of trade outcomes.

        Args:
            outcomes:     List of TradeOutcome objects.
            window_label: Label for the time window ("7d", "30d", "all_time").

        Returns:
            PerformanceSummary with all metrics.
        """
        if not outcomes:
            return self._empty_summary(window_label)

        wins = [o for o in outcomes if o.is_win]
        losses = [o for o in outcomes if o.is_loss]
        breakevens = [o for o in outcomes if not o.is_win and not o.is_loss]

        win_rate = len(wins) / (len(wins) + len(losses)) if (wins or losses) else 0.0

        win_pnls = [o.total_pnl_usd for o in wins]
        loss_pnls = [o.total_pnl_usd for o in losses]

        avg_win = float(np.mean(win_pnls)) if win_pnls else 0.0
        avg_loss = float(np.mean(loss_pnls)) if loss_pnls else 0.0

        total_pnl = sum(o.total_pnl_usd for o in outcomes)
        best = max((o.total_pnl_usd for o in outcomes), default=0.0)
        worst = min((o.total_pnl_usd for o in outcomes), default=0.0)

        pf = profit_factor(win_pnls, loss_pnls)
        drawdown = max_drawdown([o.total_pnl_usd for o in outcomes])
        avg_hold = float(np.mean([o.hold_duration_hours for o in outcomes])) if outcomes else 0.0

        loss_rate = 1.0 - win_rate
        expectancy = (win_rate * avg_win) + (loss_rate * avg_loss)

        # Score accuracy: of trades with score >= 83 (A/A+), what % won?
        high_score = [o for o in outcomes if o.entry_score >= 83.0]
        score_accuracy = (
            sum(1 for o in high_score if o.is_win) / len(high_score)
            if high_score else 0.0
        )

        # By-grade breakdown
        by_grade: Dict[str, dict] = {}
        for grade in ["A+", "A", "B"]:
            grade_trades = [o for o in outcomes if o.entry_grade == grade]
            grade_wins = [o for o in grade_trades if o.is_win]
            by_grade[grade] = {
                "count": len(grade_trades),
                "wins": len(grade_wins),
                "win_rate": len(grade_wins) / len(grade_trades) if grade_trades else 0.0,
                "total_pnl": sum(o.total_pnl_usd for o in grade_trades),
            }

        summary = PerformanceSummary(
            total_trades=len(outcomes),
            wins=len(wins),
            losses=len(losses),
            breakevens=len(breakevens),
            win_rate=win_rate,
            total_pnl_usd=total_pnl,
            avg_win_usd=avg_win,
            avg_loss_usd=avg_loss,
            best_trade_usd=best,
            worst_trade_usd=worst,
            profit_factor=pf,
            max_drawdown_usd=drawdown,
            expectancy_usd=expectancy,
            avg_hold_hours=avg_hold,
            score_accuracy=score_accuracy,
            by_grade=by_grade,
            window_label=window_label,
        )

        log.info(
            "Performance computed",
            window=window_label,
            trades=len(outcomes),
            win_rate=round(win_rate * 100, 1),
            total_pnl=round(total_pnl, 2),
            expectancy=round(expectancy, 2),
        )
        return summary

    def compute_windowed(self, outcomes: List[TradeOutcome]) -> Dict[str, PerformanceSummary]:
        """Compute summaries for 7d, 30d, and all-time windows."""
        now = utcnow()
        windows = {
            "7d": timedelta(days=7),
            "30d": timedelta(days=30),
        }
        results: Dict[str, PerformanceSummary] = {}
        for label, delta in windows.items():
            cutoff = now - delta
            windowed = [o for o in outcomes if o.exit_dt >= cutoff]
            results[label] = self.compute(windowed, label)

        results["all_time"] = self.compute(outcomes, "all_time")
        return results

    @staticmethod
    def _empty_summary(window_label: str) -> PerformanceSummary:
        return PerformanceSummary(
            total_trades=0, wins=0, losses=0, breakevens=0,
            win_rate=0.0, total_pnl_usd=0.0, avg_win_usd=0.0,
            avg_loss_usd=0.0, best_trade_usd=0.0, worst_trade_usd=0.0,
            profit_factor=0.0, max_drawdown_usd=0.0, expectancy_usd=0.0,
            avg_hold_hours=0.0, score_accuracy=0.0,
            by_grade={"A+": {}, "A": {}, "B": {}},
            window_label=window_label,
        )
