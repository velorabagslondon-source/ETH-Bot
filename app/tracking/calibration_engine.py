"""
app/tracking/calibration_engine.py

Calibration Engine

Analyzes historical performance to detect systematic biases in scoring:
  - Per-component win rate correlation
  - Score bucket accuracy (e.g., 75-80 vs 80-85 vs 85+ win rates)
  - Regime-specific accuracy
  - Outputs calibration recommendations (no automatic weight changes)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from app.logger import get_logger
from app.tracking.outcome_labeler import TradeOutcome
from app.utils.time_utils import utcnow

log = get_logger("calibration")


@dataclass
class CalibrationReport:
    """Calibration analysis report."""
    score_bucket_accuracy: Dict[str, float]   # "75-80" → win_rate
    component_correlation: Dict[str, float]   # component → PnL correlation
    regime_accuracy: Dict[str, float]         # regime → win_rate
    overfit_warning: bool
    min_sample_size_met: bool
    recommendations: List[str]
    computed_at: str = field(default_factory=lambda: utcnow().isoformat())


class CalibrationEngine:
    """
    Analyzes trade outcomes vs scoring to detect calibration drift.
    Produces recommendations for manual weight review.
    """

    MIN_SAMPLES = 20  # Minimum trades before calibration is meaningful

    def analyze(self, outcomes: List[TradeOutcome]) -> CalibrationReport:
        """
        Run full calibration analysis on trade outcomes.

        Returns:
            CalibrationReport with bucket accuracies and recommendations.
        """
        log.info("Calibration analysis started", sample_size=len(outcomes))

        if len(outcomes) < self.MIN_SAMPLES:
            return CalibrationReport(
                score_bucket_accuracy={},
                component_correlation={},
                regime_accuracy={},
                overfit_warning=False,
                min_sample_size_met=False,
                recommendations=[f"Need at least {self.MIN_SAMPLES} trades for calibration. Have {len(outcomes)}."],
            )

        bucket_accuracy = self._compute_bucket_accuracy(outcomes)
        component_corr = self._compute_component_correlation(outcomes)
        regime_acc = self._compute_regime_accuracy(outcomes)
        recommendations = self._generate_recommendations(bucket_accuracy, component_corr, regime_acc)
        overfit = self._detect_overfit(bucket_accuracy)

        report = CalibrationReport(
            score_bucket_accuracy=bucket_accuracy,
            component_correlation=component_corr,
            regime_accuracy=regime_acc,
            overfit_warning=overfit,
            min_sample_size_met=True,
            recommendations=recommendations,
        )

        log.info(
            "Calibration complete",
            buckets=len(bucket_accuracy),
            recommendations=len(recommendations),
            overfit_warning=overfit,
        )
        return report

    def _compute_bucket_accuracy(self, outcomes: List[TradeOutcome]) -> Dict[str, float]:
        """Compute win rate per score bucket (75-80, 80-85, 85-90, 90+)."""
        buckets = [(75, 80), (80, 85), (85, 90), (90, 101)]
        result: Dict[str, float] = {}

        for lo, hi in buckets:
            label = f"{lo}-{hi}" if hi < 101 else f"{lo}+"
            bucket_trades = [o for o in outcomes if lo <= o.entry_score < hi]
            if not bucket_trades:
                continue
            wins = sum(1 for o in bucket_trades if o.is_win)
            result[label] = wins / len(bucket_trades)

        return result

    def _compute_component_correlation(self, outcomes: List[TradeOutcome]) -> Dict[str, float]:
        """
        Correlate each scoring component with trade PnL.
        High correlation → component is predictive.
        Near-zero → component may be noise.
        """
        if not outcomes:
            return {}

        # We don't have component scores stored per-outcome in this implementation
        # (would require DB join). Return placeholder with overall score correlation.
        scores = np.array([o.entry_score for o in outcomes])
        pnls = np.array([o.total_pnl_usd for o in outcomes])

        if len(scores) < 5 or np.std(scores) == 0:
            return {"total_score": 0.0}

        corr = float(np.corrcoef(scores, pnls)[0, 1])
        return {"total_score": corr}

    def _compute_regime_accuracy(self, outcomes: List[TradeOutcome]) -> Dict[str, float]:
        """Win rate broken down by regime at trade entry."""
        regimes: Dict[str, List[TradeOutcome]] = {}
        for o in outcomes:
            # Regime is embedded in notes as "regime:TRENDING_LOW_VOL"
            regime = "UNKNOWN"
            for note in (o.notes or []):
                if note.startswith("regime:"):
                    regime = note.split(":")[1]
                    break
            regimes.setdefault(regime, []).append(o)

        result: Dict[str, float] = {}
        for regime, trades in regimes.items():
            wins = sum(1 for t in trades if t.is_win)
            result[regime] = wins / len(trades) if trades else 0.0

        return result

    def _generate_recommendations(
        self,
        bucket_accuracy: Dict[str, float],
        component_corr: Dict[str, float],
        regime_accuracy: Dict[str, float],
    ) -> List[str]:
        recs: List[str] = []

        # Bucket monotonicity: higher score should → higher win rate
        buckets_ordered = ["75-80", "80-85", "85-90", "90+"]
        rates = [bucket_accuracy.get(b, None) for b in buckets_ordered]
        rates_valid = [r for r in rates if r is not None]

        if len(rates_valid) >= 2:
            is_monotone = all(rates_valid[i] <= rates_valid[i + 1] for i in range(len(rates_valid) - 1))
            if not is_monotone:
                recs.append("REVIEW: Score buckets are not monotonically accurate. Weights may need rebalancing.")

        # Low score correlation
        overall_corr = component_corr.get("total_score", 1.0)
        if abs(overall_corr) < 0.15:
            recs.append(f"WARNING: Total score has low correlation with PnL ({overall_corr:.2f}). Scoring model may need review.")

        # 90+ bucket underperforming
        top_bucket_rate = bucket_accuracy.get("90+", None)
        if top_bucket_rate is not None and top_bucket_rate < 0.55:
            recs.append(f"WARNING: A+ signals (90+) win rate is {top_bucket_rate:.0%}. Expected >55%.")

        if not recs:
            recs.append("Model appears well-calibrated. No immediate action needed.")

        return recs

    @staticmethod
    def _detect_overfit(bucket_accuracy: Dict[str, float]) -> bool:
        """Detect suspicious monotone perfection (possible overfitting)."""
        rates = list(bucket_accuracy.values())
        if len(rates) < 3:
            return False
        return max(rates) > 0.90 and min(rates) > 0.70
