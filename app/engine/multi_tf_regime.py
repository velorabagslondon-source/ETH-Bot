"""
app/engine/multi_tf_regime.py

Feature 20 — Multi-Timeframe Regime Analyzer
==============================================

Computes the market regime independently across multiple rolling time
windows (24 h, 48 h, 7 d, 30 d) using the available signal and market
state data.  Lets the trader quickly see whether short-term and
long-term conditions are aligned.

Endpoint powered by this module:
    GET /api/regime/multi   — regime classification across 4 time windows

Response shape:
    {
      "timeframes": [
        {
          "window":          "24h",
          "label":           "Intraday",
          "regime":          "HIGH_VOL",
          "signal_count":    8,
          "avg_dvol_rank":   74.3,
          "avg_score":       71.2,
          "dominant_bias":   "BEARISH",
          "win_rate":        0.60,
          "alignment":       "ALIGNED"   # or "CONFLICTED"
        },
        { "window": "48h",  … },
        { "window": "7d",   … },
        { "window": "30d",  … }
      ],
      "overall_alignment":  "ALIGNED",  # all 4 agree
      "recommended_mode":   "AGGRESSIVE",  # AGGRESSIVE | NORMAL | CONSERVATIVE | PAUSE
      "alignment_score":    0.75,          # 0–1
      "generated_at":       "…"
    }

Regime classification rules:
    avg_dvol_rank >= 80   → EXTREME_VOL
    avg_dvol_rank >= 60   → HIGH_VOL
    avg_dvol_rank >= 40   → NORMAL
    avg_dvol_rank <  40   → LOW_VOL
    (ties broken by dominant signal bias)

Usage:
    from app.engine.multi_tf_regime import MultiTFRegime
    analyzer = MultiTFRegime()
    result   = analyzer.analyze(state)
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from app.logger import get_logger

log = get_logger("multi_tf_regime")
UTC = timezone.utc

_WINDOWS = [
    ("24h",  "Intraday",   timedelta(hours=24)),
    ("48h",  "Short-Term", timedelta(hours=48)),
    ("7d",   "Weekly",     timedelta(days=7)),
    ("30d",  "Monthly",    timedelta(days=30)),
]

_REGIMES_ORDERED = ["EXTREME_VOL", "HIGH_VOL", "NORMAL", "LOW_VOL"]


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _classify_regime(avg_dvol_rank: float) -> str:
    if avg_dvol_rank >= 80:
        return "EXTREME_VOL"
    if avg_dvol_rank >= 60:
        return "HIGH_VOL"
    if avg_dvol_rank >= 40:
        return "NORMAL"
    return "LOW_VOL"


def _recommend_mode(frames: List[dict], alignment: str) -> str:
    """Derive trading mode recommendation from multi-TF regime picture."""
    if not frames:
        return "PAUSE"

    # Use 24h frame as primary driver
    primary = frames[0]
    regime  = primary.get("regime", "NORMAL")
    wr      = primary.get("win_rate", 0.5)
    score   = primary.get("avg_score", 0.0)

    if alignment == "CONFLICTED":
        return "CONSERVATIVE"

    if regime == "EXTREME_VOL":
        return "CONSERVATIVE"
    if regime == "HIGH_VOL" and wr >= 0.55 and score >= 65:
        return "AGGRESSIVE"
    if regime == "NORMAL" and wr >= 0.50:
        return "NORMAL"
    if regime == "LOW_VOL":
        return "CONSERVATIVE"

    return "NORMAL"


class MultiTFRegime:
    """Compute regime classification across multiple timeframes."""

    # ── Public API ──────────────────────────────────────────────────────────

    def analyze(self, state: dict) -> dict:
        """
        Analyze regime across all configured time windows.

        Parameters
        ----------
        state : dict
            _dashboard_state dict (contains recent_signals + market data).

        Returns
        -------
        dict — see module docstring for shape.
        """
        signals     = state.get("recent_signals", [])
        dvol_current = _safe_float(state.get("dvol_current"), 0.0)
        dvol_rank    = _safe_float(state.get("dvol_rank"),    50.0)
        now          = datetime.now(UTC)

        frames: List[dict] = []

        for window_key, label, delta in _WINDOWS:
            cutoff   = now - delta
            subset   = self._signals_since(signals, cutoff)
            frame    = self._compute_frame(
                window_key, label, subset, dvol_current, dvol_rank
            )
            frames.append(frame)

        # Alignment: check if all non-empty frames agree on regime
        regimes = [f["regime"] for f in frames if f["signal_count"] > 0]
        if len(set(regimes)) <= 1:
            alignment = "ALIGNED"
        elif len(set(regimes)) == 2:
            alignment = "MIXED"
        else:
            alignment = "CONFLICTED"

        # Label alignment per frame relative to majority vote
        majority = Counter(regimes).most_common(1)[0][0] if regimes else "NORMAL"
        for f in frames:
            f["alignment"] = "ALIGNED" if (
                f["signal_count"] == 0 or f["regime"] == majority
            ) else "CONFLICTED"

        alignment_score = round(
            regimes.count(majority) / len(regimes) if regimes else 0.0, 2
        )

        mode = _recommend_mode(frames, alignment)

        return {
            "timeframes":        frames,
            "overall_alignment": alignment,
            "recommended_mode":  mode,
            "alignment_score":   alignment_score,
            "generated_at":      now.isoformat(),
        }

    # ── Private helpers ─────────────────────────────────────────────────────

    @staticmethod
    def _signals_since(signals: List[dict], cutoff: datetime) -> List[dict]:
        result = []
        for s in signals:
            raw = s.get("generated_at") or s.get("created_at") or ""
            if not raw:
                continue
            try:
                ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
            except (ValueError, TypeError):
                continue
            if ts >= cutoff:
                result.append(s)
        return result

    @staticmethod
    def _compute_frame(
        window:       str,
        label:        str,
        signals:      List[dict],
        dvol_current: float,
        dvol_rank:    float,
    ) -> dict:
        n = len(signals)

        if n == 0:
            return {
                "window":        window,
                "label":         label,
                "regime":        _classify_regime(dvol_rank),
                "signal_count":  0,
                "avg_dvol_rank": round(dvol_rank, 1),
                "avg_score":     0.0,
                "dominant_bias": "—",
                "win_rate":      0.0,
                "alignment":     "—",
            }

        dvol_ranks = [_safe_float(s.get("dvol_rank_30d"), dvol_rank) for s in signals]
        scores     = [_safe_float(s.get("score"), 0.0) for s in signals]
        biases     = [str(s.get("bias") or "NEUTRAL").upper() for s in signals]

        avg_dvol = sum(dvol_ranks) / n
        avg_score = sum(scores) / n

        bias_counts = Counter(biases)
        dominant_bias = bias_counts.most_common(1)[0][0] if bias_counts else "NEUTRAL"

        wins   = sum(1 for s in signals if str(s.get("status","")).upper() == "WIN")
        losses = sum(1 for s in signals if str(s.get("status","")).upper() == "LOSS")
        decided = wins + losses
        win_rate = round(wins / decided, 4) if decided else 0.0

        regime = _classify_regime(avg_dvol)

        return {
            "window":        window,
            "label":         label,
            "regime":        regime,
            "signal_count":  n,
            "avg_dvol_rank": round(avg_dvol, 1),
            "avg_score":     round(avg_score, 1),
            "dominant_bias": dominant_bias,
            "win_rate":      win_rate,
            "alignment":     "—",   # filled in by caller
        }
