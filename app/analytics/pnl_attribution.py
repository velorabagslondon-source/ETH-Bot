"""
app/analytics/pnl_attribution.py

Feature 17 — PnL Attribution Breakdown Engine
===============================================

Breaks down realized P&L and win rates across multiple dimensions so
traders can see *which* conditions are actually profitable.

Dimensions:
    • by_strategy   — grouped by signal strategy name
    • by_grade      — A+, A, B, FAIL
    • by_bias       — BULLISH, BEARISH, NEUTRAL
    • by_regime     — LOW_VOL, NORMAL, HIGH_VOL, EXTREME, etc.
    • by_dte_bucket — 0-7 DTE, 8-14 DTE, 15-21 DTE, 21+ DTE

Endpoints powered by this module (registered in routes.py):
    GET /api/analytics/pnl_attribution  — full multi-dim attribution bundle

Response shape:
    {
      "by_strategy": [
        {
          "label":       "put_spread",
          "total_pnl":   340.00,
          "win_rate":    0.72,
          "trades":      25,
          "avg_pnl":     13.60,
          "profit_factor": 2.1
        }, …
      ],
      "by_grade": […],
      "by_bias":  […],
      "by_regime": […],
      "by_dte_bucket": […],
      "summary": {
          "best_strategy": "put_spread",
          "worst_strategy": "straddle",
          "best_grade": "A+",
          "most_trades_bias": "BEARISH"
      },
      "generated_at": "…"
    }

Usage:
    from app.analytics.pnl_attribution import PnLAttribution
    engine = PnLAttribution()
    result = engine.full_attribution(state["recent_signals"])
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from app.logger import get_logger

log  = get_logger("pnl_attribution")
UTC  = timezone.utc

_DTE_BUCKETS = [
    ("0–7 DTE",  0,  7),
    ("8–14 DTE", 8,  14),
    ("15–21 DTE",15, 21),
    ("22+ DTE",  22, 9999),
]


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _compute_group_stats(signals: List[dict]) -> dict:
    """Compute aggregated stats from a slice of signals."""
    wins = losses = 0
    pnl_list: List[float] = []

    for s in signals:
        status = str(s.get("status") or "").upper()
        pnl    = _safe_float(s.get("pnl_usd"))

        if status == "WIN":
            wins += 1
            pnl_list.append(pnl)
        elif status == "LOSS":
            losses += 1
            pnl_list.append(pnl)
        elif status in ("BREAKEVEN", "BE"):
            pnl_list.append(0.0)

    decided = wins + losses
    win_rate = wins / decided if decided else 0.0
    total_pnl = sum(pnl_list)
    avg_pnl = total_pnl / len(pnl_list) if pnl_list else 0.0

    win_pnls  = [p for p in pnl_list if p > 0]
    loss_pnls = [p for p in pnl_list if p < 0]
    gross_profit = sum(win_pnls)
    gross_loss   = abs(sum(loss_pnls))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (
        float("inf") if gross_profit > 0 else 0.0
    )

    return {
        "trades":        len(signals),
        "decided":       decided,
        "wins":          wins,
        "losses":        losses,
        "win_rate":      round(win_rate, 4),
        "total_pnl":     round(total_pnl, 2),
        "avg_pnl":       round(avg_pnl, 2),
        "profit_factor": round(min(profit_factor, 99.0), 2),
    }


class PnLAttribution:
    """Compute multi-dimensional P&L attribution from a signals list."""

    # ── Public API ──────────────────────────────────────────────────────────

    def full_attribution(self, signals: List[dict]) -> dict:
        """
        Return the full attribution bundle across all dimensions.

        Parameters
        ----------
        signals : list[dict]
            Raw signal dicts from _dashboard_state["recent_signals"].

        Returns
        -------
        dict — see module docstring for shape.
        """
        closed = [
            s for s in signals
            if str(s.get("status") or "").upper() in ("WIN", "LOSS", "BREAKEVEN", "BE")
        ]

        by_strategy  = self._group_by(closed, "strategy")
        by_grade     = self._group_by(closed, "grade",  order=["A+", "A", "B", "FAIL"])
        by_bias      = self._group_by(closed, "bias",   order=["BULLISH", "BEARISH", "NEUTRAL"])
        by_regime    = self._group_by(closed, "regime")
        by_dte       = self._group_by_dte(closed)

        # Summary: best/worst per key dimension
        summary = self._build_summary(by_strategy, by_grade, by_bias)

        return {
            "by_strategy":   by_strategy,
            "by_grade":      by_grade,
            "by_bias":       by_bias,
            "by_regime":     by_regime,
            "by_dte_bucket": by_dte,
            "summary":       summary,
            "total_closed":  len(closed),
            "generated_at":  datetime.now(UTC).isoformat(),
        }

    # ── Private helpers ─────────────────────────────────────────────────────

    def _group_by(
        self,
        signals: List[dict],
        field: str,
        order: List[str] | None = None,
    ) -> List[dict]:
        """Group signals by a string field and return sorted attribution rows."""
        groups: Dict[str, List[dict]] = defaultdict(list)
        for s in signals:
            key = str(s.get(field) or "UNKNOWN").upper()
            groups[key].append(s)

        rows: List[dict] = []
        keys = order if order else sorted(groups.keys())
        # Also add any keys not in the order list
        for k in groups:
            if order and k not in order:
                keys.append(k)

        seen = set()
        for k in keys:
            if k in seen or k not in groups:
                continue
            seen.add(k)
            stats = _compute_group_stats(groups[k])
            rows.append({"label": k, **stats})

        # Sort descending by total PnL
        rows.sort(key=lambda r: r["total_pnl"], reverse=True)
        return rows

    def _group_by_dte(self, signals: List[dict]) -> List[dict]:
        """Group by DTE bucket (uses dte or days_to_expiry field)."""
        bucket_signals: Dict[str, List[dict]] = defaultdict(list)

        for s in signals:
            dte = _safe_int(s.get("dte") or s.get("days_to_expiry"), -1)
            label = "Unknown DTE"
            for name, lo, hi in _DTE_BUCKETS:
                if lo <= dte <= hi:
                    label = name
                    break
            bucket_signals[label].append(s)

        rows: List[dict] = []
        for name, lo, hi in _DTE_BUCKETS:
            if name in bucket_signals:
                stats = _compute_group_stats(bucket_signals[name])
                rows.append({"label": name, **stats})

        if "Unknown DTE" in bucket_signals:
            stats = _compute_group_stats(bucket_signals["Unknown DTE"])
            rows.append({"label": "Unknown DTE", **stats})

        return rows

    @staticmethod
    def _build_summary(
        by_strategy: List[dict],
        by_grade: List[dict],
        by_bias: List[dict],
    ) -> dict:
        """Pick the best/worst performers per dimension."""
        def _best(rows: List[dict], key: str = "total_pnl") -> str:
            valid = [r for r in rows if r.get("decided", 0) >= 3]
            return max(valid, key=lambda r: r[key], default={}).get("label", "—")

        def _worst(rows: List[dict], key: str = "total_pnl") -> str:
            valid = [r for r in rows if r.get("decided", 0) >= 3]
            return min(valid, key=lambda r: r[key], default={}).get("label", "—")

        def _most_trades(rows: List[dict]) -> str:
            return max(rows, key=lambda r: r["trades"], default={}).get("label", "—")

        return {
            "best_strategy":    _best(by_strategy),
            "worst_strategy":   _worst(by_strategy),
            "best_grade":       _best(by_grade, "win_rate"),
            "most_trades_bias": _most_trades(by_bias),
        }
