"""
app/engine/premium_f5_confidence_calibrator.py

PREMIUM FEATURE 5: Adaptive Signal Confidence Calibrator

A self-improving accuracy layer that uses historical signal outcomes to
dynamically recalibrate confidence scores and fine-tune which conditions
produce the highest win rates.

Core mechanism:
  - Maintains a rolling pattern database (strategy × regime × vol_regime × session)
  - After each signal closes, the outcome (WIN/LOSS/PARTIAL) updates the pattern
  - At signal generation time, looks up matching patterns and adjusts final score
  - Low historical win-rate patterns get their score PENALIZED
  - High historical win-rate patterns get a BOOST
  - New patterns (no history) get a small neutral bonus to encourage exploration

Additionally provides:
  - Regime-specific calibration: knows which regimes + strategies actually work
  - Volatility regime calibration: e.g. long_call in LOW_VOL wins more
  - Time-of-day calibration: tracks win rate by session (NY/LONDON/ASIA)
  - Kelly fraction calculator: recommends optimal position sizing based on win rate

This is the "accuracy intelligence" layer that makes the bot smarter over time.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from app.logger import get_logger

log = get_logger("premium_confidence_calibrator")

UTC = timezone.utc

# Where to persist the calibration database
CALIBRATION_DB_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "data", "calibration_db.json"
)

# Minimum samples before we trust a pattern
MIN_SAMPLES_FOR_TRUST = 5

# Kelly fraction cap (never bet more than 25% of suggested size)
MAX_KELLY_FRACTION = 0.25


@dataclass
class PatternRecord:
    """Win/loss record for a specific market pattern."""
    pattern_key: str
    wins: int = 0
    losses: int = 0
    partial_wins: int = 0
    total_pnl_pct: float = 0.0  # Sum of PnL % from all outcomes

    @property
    def total(self) -> int:
        return self.wins + self.losses + self.partial_wins

    @property
    def win_rate(self) -> float:
        if self.total < MIN_SAMPLES_FOR_TRUST:
            return 0.55  # Default neutral assumption
        return (self.wins + 0.5 * self.partial_wins) / self.total

    @property
    def avg_pnl_pct(self) -> float:
        if self.total == 0:
            return 0.0
        return self.total_pnl_pct / self.total

    @property
    def is_trusted(self) -> bool:
        return self.total >= MIN_SAMPLES_FOR_TRUST


@dataclass
class CalibrationResult:
    pattern_key: str
    historical_win_rate: float         # 0–1 win rate for this pattern
    sample_count: int
    is_trusted: bool
    score_adjustment: float            # positive = boost, negative = penalty
    kelly_fraction: float              # recommended position size fraction
    calibrated_score: float            # original_score + adjustment (capped 0–100)
    regime_insight: str                # human-readable insight
    notes: List[str] = field(default_factory=list)


class ConfidenceCalibrator:
    """
    Stateful calibrator that persists and loads pattern win/loss history.
    Instantiated once per scheduler run.
    """

    def __init__(self, db_path: str = CALIBRATION_DB_PATH):
        self._db_path = db_path
        self._patterns: Dict[str, PatternRecord] = {}
        self._load()

    # ── Persistence ────────────────────────────────────────────────────────

    def _load(self) -> None:
        try:
            if os.path.exists(self._db_path):
                with open(self._db_path, "r") as f:
                    raw = json.load(f)
                for key, data in raw.items():
                    rec = PatternRecord(**data)
                    self._patterns[key] = rec
                log.info("Calibration DB loaded", patterns=len(self._patterns))
        except Exception as e:
            log.warning("Failed to load calibration DB", error=str(e))
            self._patterns = {}

    def save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self._db_path), exist_ok=True)
            with open(self._db_path, "w") as f:
                json.dump(
                    {k: asdict(v) for k, v in self._patterns.items()},
                    f, indent=2
                )
        except Exception as e:
            log.warning("Failed to save calibration DB", error=str(e))

    # ── Pattern key construction ───────────────────────────────────────────

    @staticmethod
    def build_pattern_key(
        strategy: str,
        regime: str,
        vol_regime: str,
        session: str,
        grade: str,
    ) -> str:
        """Build a hashable key from signal conditions."""
        return f"{strategy}|{regime}|{vol_regime}|{session}|{grade}"

    # ── Outcome recording ──────────────────────────────────────────────────

    def record_outcome(
        self,
        pattern_key: str,
        outcome: str,    # WIN / LOSS / PARTIAL_WIN
        pnl_pct: float,
    ) -> None:
        """Record the outcome of a closed signal to update pattern history."""
        if pattern_key not in self._patterns:
            self._patterns[pattern_key] = PatternRecord(pattern_key=pattern_key)

        rec = self._patterns[pattern_key]
        if outcome == "WIN":
            rec.wins += 1
        elif outcome == "LOSS":
            rec.losses += 1
        else:
            rec.partial_wins += 1
        rec.total_pnl_pct += pnl_pct

        log.info(
            "Pattern outcome recorded",
            key=pattern_key,
            outcome=outcome,
            pnl_pct=round(pnl_pct, 2),
            new_win_rate=round(rec.win_rate, 3),
            total_samples=rec.total,
        )
        self.save()

    # ── Calibration at signal generation time ─────────────────────────────

    def calibrate(
        self,
        raw_score: float,
        strategy: str,
        regime: str,
        vol_regime: str,
        session: str,
        grade: str,
        base_win_probability: float = 0.55,
    ) -> CalibrationResult:
        """
        Apply historical calibration to adjust the raw signal score.

        Args:
            raw_score:            Score from stage7 scoring (0–100).
            strategy:             e.g. "long_call"
            regime:               e.g. "TRENDING_LOW_VOL"
            vol_regime:           e.g. "CHEAP"
            session:              e.g. "NY"
            grade:                e.g. "A+"
            base_win_probability: Prior win rate assumption (before calibration).

        Returns:
            CalibrationResult with adjusted score and Kelly fraction.
        """
        notes: List[str] = []
        pattern_key = self.build_pattern_key(strategy, regime, vol_regime, session, grade)

        rec = self._patterns.get(pattern_key)
        if rec is None:
            # New pattern — small exploration bonus
            rec = PatternRecord(pattern_key=pattern_key)
            notes.append("new_pattern_exploration_bonus")

        win_rate = rec.win_rate
        sample_count = rec.total
        is_trusted = rec.is_trusted

        # ── Score adjustment based on win rate vs baseline ─────────────────
        win_rate_delta = win_rate - base_win_probability

        if not is_trusted:
            # Not enough data — small positive nudge for exploration
            score_adjustment = 1.5
            notes.append(f"insufficient_samples_{sample_count}_using_prior")
        elif win_rate >= 0.75:
            # High performer: boost
            score_adjustment = min(8.0, win_rate_delta * 20.0)
            notes.append(f"high_winrate_pattern_{win_rate:.0%}_boost")
        elif win_rate >= 0.60:
            # Above average
            score_adjustment = win_rate_delta * 10.0
            notes.append(f"above_avg_pattern_{win_rate:.0%}")
        elif win_rate >= 0.45:
            # Near average — slight penalty
            score_adjustment = win_rate_delta * 5.0
        else:
            # Below average: penalize
            score_adjustment = max(-10.0, win_rate_delta * 15.0)
            notes.append(f"low_winrate_pattern_{win_rate:.0%}_penalty")

        # Regime-specific insight
        regime_insight = _generate_insight(strategy, regime, vol_regime, win_rate, sample_count)

        # Kelly fraction: f* = (bp - q) / b where b = avg_gain/avg_loss ratio
        # Simplified: use win_rate and fixed 1:1.5 RR assumption
        b = 1.5  # reward/risk ratio
        p = win_rate
        q = 1 - p
        kelly_raw = (b * p - q) / b
        kelly_fraction = float(max(0.0, min(MAX_KELLY_FRACTION, kelly_raw)))

        calibrated_score = float(max(0.0, min(100.0, raw_score + score_adjustment)))

        log.info(
            "Signal calibrated",
            pattern=pattern_key,
            raw_score=round(raw_score, 2),
            adjustment=round(score_adjustment, 2),
            calibrated=round(calibrated_score, 2),
            win_rate=round(win_rate, 3),
            kelly=round(kelly_fraction, 3),
            trusted=is_trusted,
        )

        return CalibrationResult(
            pattern_key=pattern_key,
            historical_win_rate=round(win_rate, 4),
            sample_count=sample_count,
            is_trusted=is_trusted,
            score_adjustment=round(score_adjustment, 2),
            kelly_fraction=round(kelly_fraction, 4),
            calibrated_score=round(calibrated_score, 2),
            regime_insight=regime_insight,
            notes=notes,
        )

    def get_top_patterns(self, n: int = 5) -> List[Tuple[str, float]]:
        """Return top N patterns by win rate (trusted only)."""
        trusted = [(k, v.win_rate) for k, v in self._patterns.items() if v.is_trusted]
        return sorted(trusted, key=lambda x: x[1], reverse=True)[:n]

    def get_worst_patterns(self, n: int = 5) -> List[Tuple[str, float]]:
        """Return worst N patterns by win rate (trusted only)."""
        trusted = [(k, v.win_rate) for k, v in self._patterns.items() if v.is_trusted]
        return sorted(trusted, key=lambda x: x[1])[:n]

    def get_summary(self) -> dict:
        """Return summary statistics for dashboard display."""
        trusted = [v for v in self._patterns.values() if v.is_trusted]
        if not trusted:
            return {"total_patterns": 0, "avg_win_rate": 0.0, "total_signals_tracked": 0}
        avg_wr = sum(v.win_rate for v in trusted) / len(trusted)
        total_signals = sum(v.total for v in self._patterns.values())
        return {
            "total_patterns": len(self._patterns),
            "trusted_patterns": len(trusted),
            "avg_win_rate": round(avg_wr, 4),
            "total_signals_tracked": total_signals,
            "top_patterns": self.get_top_patterns(3),
            "worst_patterns": self.get_worst_patterns(3),
        }


def _generate_insight(
    strategy: str,
    regime: str,
    vol_regime: str,
    win_rate: float,
    samples: int,
) -> str:
    """Generate a human-readable calibration insight."""
    if samples < MIN_SAMPLES_FOR_TRUST:
        return f"New pattern for {strategy} in {regime} — gathering data"
    if win_rate >= 0.70:
        return f"{strategy} in {regime}/{vol_regime} has {win_rate:.0%} win rate over {samples} trades — strong edge"
    if win_rate <= 0.40:
        return f"CAUTION: {strategy} in {regime}/{vol_regime} has only {win_rate:.0%} win rate — consider skipping"
    return f"{strategy} in {regime}/{vol_regime}: {win_rate:.0%} win rate across {samples} trades"


# ── Module-level singleton ─────────────────────────────────────────────────
_calibrator: Optional[ConfidenceCalibrator] = None


def get_calibrator() -> ConfidenceCalibrator:
    """Return or create the module-level calibrator singleton."""
    global _calibrator
    if _calibrator is None:
        _calibrator = ConfidenceCalibrator()
    return _calibrator
