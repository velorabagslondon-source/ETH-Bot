"""
app/analytics/signal_heatmap.py

Feature 16 — Signal Heatmap Calendar
======================================

Generates a 30-day rolling calendar heatmap showing signal activity,
grade distribution, and daily win/loss outcomes.  All computation is
O(n) over the recent_signals list; no DB queries required.

Endpoints powered by this module (registered in routes.py):
    GET /api/analytics/heatmap          — 30-day calendar heatmap JSON
    GET /api/analytics/heatmap/week     — current-week breakdown by hour

Response shape (heatmap):
    {
      "days": [
        {
          "date":       "2025-04-01",
          "weekday":    "Tue",
          "total":      12,
          "a_plus":     3,
          "a":          4,
          "b":          3,
          "fail":       2,
          "wins":       5,
          "losses":     3,
          "pending":    4,
          "pnl_usd":    124.50,
          "intensity":  0.75          # 0.0–1.0 for CSS heat coloring
        },
        …
      ],
      "peak_day":   "2025-04-12",
      "peak_count": 18,
      "generated_at": "…"
    }

Usage:
    from app.analytics.signal_heatmap import SignalHeatmap
    engine = SignalHeatmap()
    result = engine.calendar(state["recent_signals"], days=30)
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from app.logger import get_logger

log = get_logger("signal_heatmap")
UTC = timezone.utc

_WEEKDAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


class SignalHeatmap:
    """Computes calendar-style heatmap data from the signals list."""

    # ── Public API ──────────────────────────────────────────────────────────

    def calendar(
        self,
        signals: List[dict],
        days: int = 30,
    ) -> dict:
        """
        Return a per-day breakdown for the last `days` calendar days.

        Parameters
        ----------
        signals : list[dict]
            Raw signal dicts from _dashboard_state["recent_signals"].
        days : int
            Rolling window length (default 30).

        Returns
        -------
        dict with keys: days (list), peak_day, peak_count, generated_at
        """
        now   = datetime.now(UTC)
        start = (now - timedelta(days=days - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        # Build per-date buckets
        buckets: Dict[str, dict] = {}
        cur = start
        while cur <= now:
            key = cur.strftime("%Y-%m-%d")
            buckets[key] = {
                "date":    key,
                "weekday": _WEEKDAY_SHORT[cur.weekday()],
                "total":   0,
                "a_plus":  0,
                "a":       0,
                "b":       0,
                "fail":    0,
                "wins":    0,
                "losses":  0,
                "pending": 0,
                "pnl_usd": 0.0,
            }
            cur += timedelta(days=1)

        # Populate buckets from signals
        for sig in signals:
            raw_ts = sig.get("generated_at") or sig.get("created_at") or ""
            if not raw_ts:
                continue
            try:
                ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
            except (ValueError, TypeError):
                continue

            date_key = ts.strftime("%Y-%m-%d")
            if date_key not in buckets:
                continue

            bkt   = buckets[date_key]
            grade  = str(sig.get("grade") or "FAIL").upper()
            status = str(sig.get("status") or "PENDING").upper()
            pnl    = _safe_float(sig.get("pnl_usd"))

            bkt["total"] += 1
            if grade == "A+":
                bkt["a_plus"] += 1
            elif grade == "A":
                bkt["a"] += 1
            elif grade == "B":
                bkt["b"] += 1
            else:
                bkt["fail"] += 1

            if status == "WIN":
                bkt["wins"]   += 1
                bkt["pnl_usd"] += pnl
            elif status in ("LOSS",):
                bkt["losses"]  += 1
                bkt["pnl_usd"] += pnl
            else:
                bkt["pending"] += 1

        # Compute intensity (0–1) relative to busiest day
        day_list  = list(buckets.values())
        peak_count = max((d["total"] for d in day_list), default=1)
        peak_count  = max(peak_count, 1)

        for d in day_list:
            d["intensity"] = round(d["total"] / peak_count, 3)

        peak_day = max(buckets, key=lambda k: buckets[k]["total"], default="")

        return {
            "days":         day_list,
            "peak_day":     peak_day,
            "peak_count":   peak_count,
            "window_days":  days,
            "generated_at": now.isoformat(),
        }

    def week_by_hour(self, signals: List[dict]) -> dict:
        """
        Return signal frequency broken down by UTC hour for the past 7 days.

        Returns
        -------
        dict with keys: hours (list[int 0-23]), counts (list[int]),
                        peak_hour, generated_at
        """
        now   = datetime.now(UTC)
        start = now - timedelta(days=7)

        hour_counts: Dict[int, int] = defaultdict(int)

        for sig in signals:
            raw_ts = sig.get("generated_at") or sig.get("created_at") or ""
            if not raw_ts:
                continue
            try:
                ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
            except (ValueError, TypeError):
                continue

            if ts < start:
                continue

            hour_counts[ts.hour] += 1

        hours  = list(range(24))
        counts = [hour_counts[h] for h in hours]
        peak_hour = max(hours, key=lambda h: hour_counts[h]) if any(counts) else 0

        return {
            "hours":        hours,
            "counts":       counts,
            "peak_hour":    peak_hour,
            "generated_at": now.isoformat(),
        }
