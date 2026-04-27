"""
app/analytics/signal_analytics.py

Feature 12 — Advanced Signal Analytics Engine
==============================================

Computes multi-dimensional performance analytics from the dashboard state.
All computations are read-only and run in O(n) over the signals list.

Endpoints powered by this module (registered in routes.py):
    GET /api/analytics/summary          — full analytics bundle
    GET /api/analytics/by_strategy      — win rate / PnL grouped by strategy
    GET /api/analytics/by_grade         — performance grouped by grade (A+/A/B/FAIL)
    GET /api/analytics/by_hour          — signal generation heatmap (UTC hour)
    GET /api/analytics/iv_performance   — win rate bucketed by IV rank at entry
    GET /api/analytics/dte_performance  — win rate bucketed by DTE at signal time

All endpoints return JSON safe for Chart.js consumption.

Usage:
    from app.analytics.signal_analytics import SignalAnalytics
    engine = SignalAnalytics()
    result = engine.full_bundle(state["recent_signals"])
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.logger import get_logger

log = get_logger("analytics")
UTC = timezone.utc

_GRADE_ORDER = ["A+", "A", "B", "FAIL", "—"]


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _win_loss_stats(signals: List[dict]) -> dict:
    """Compute win/loss/breakeven counts and PnL from a signal slice."""
    wins = losses = breakevens = 0
    pnl_list: List[float] = []

    for s in signals:
        status = s.get("status", "")
        pnl    = _safe_float(s.get("pnl_usd"))

        if status == "WIN":
            wins += 1
            pnl_list.append(pnl)
        elif status == "LOSS":
            losses += 1
            pnl_list.append(pnl)
        elif status in ("BREAKEVEN", "BE"):
            breakevens += 1
            pnl_list.append(0.0)

    decided   = wins + losses
    win_rate  = wins / decided if decided else 0.0
    total_pnl = sum(pnl_list)
    avg_pnl   = total_pnl / len(pnl_list) if pnl_list else 0.0

    win_pnls  = [p for p in pnl_list if p > 0]
    loss_pnls = [p for p in pnl_list if p < 0]
    avg_win   = sum(win_pnls)  / len(win_pnls)  if win_pnls  else 0.0
    avg_loss  = sum(loss_pnls) / len(loss_pnls) if loss_pnls else 0.0

    gross_profit = sum(win_pnls)
    gross_loss   = abs(sum(loss_pnls))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (
        float("inf") if gross_profit > 0 else 0.0
    )

    return {
        "total":        len(signals),
        "decided":      decided,
        "wins":         wins,
        "losses":       losses,
        "breakevens":   breakevens,
        "win_rate":     round(win_rate, 4),
        "win_rate_pct": round(win_rate * 100, 1),
        "total_pnl":    round(total_pnl, 2),
        "avg_pnl":      round(avg_pnl, 2),
        "avg_win":      round(avg_win, 2),
        "avg_loss":     round(avg_loss, 2),
        "profit_factor": round(profit_factor, 2) if profit_factor != float("inf") else 999.0,
    }


class SignalAnalytics:
    """
    Stateless analytics engine — instantiate once, call methods with fresh data.
    """

    # ── By-Strategy breakdown ─────────────────────────────────────────────

    def by_strategy(self, signals: List[dict]) -> List[dict]:
        """
        Group signals by strategy name and compute stats for each group.
        Returns list sorted by total_pnl descending.
        """
        buckets: Dict[str, List[dict]] = defaultdict(list)
        for s in signals:
            key = s.get("strategy", "unknown").replace("_", " ").title()
            buckets[key].append(s)

        rows = []
        for strategy, group in buckets.items():
            stats = _win_loss_stats(group)
            stats["strategy"] = strategy
            rows.append(stats)

        rows.sort(key=lambda r: r["total_pnl"], reverse=True)
        return rows

    # ── By-Grade breakdown ────────────────────────────────────────────────

    def by_grade(self, signals: List[dict]) -> List[dict]:
        """
        Group signals by grade (A+, A, B, FAIL) with stats.
        Returns rows in canonical grade order.
        """
        buckets: Dict[str, List[dict]] = defaultdict(list)
        for s in signals:
            grade = s.get("grade", "—")
            buckets[grade].append(s)

        rows = []
        for grade in _GRADE_ORDER:
            if grade not in buckets:
                continue
            group = buckets[grade]
            stats = _win_loss_stats(group)
            stats["grade"] = grade
            # Avg score within grade
            scores = [_safe_float(s.get("score")) for s in group if s.get("score") is not None]
            stats["avg_score"] = round(sum(scores) / len(scores), 1) if scores else 0.0
            rows.append(stats)

        return rows

    # ── By-Hour heatmap ───────────────────────────────────────────────────

    def by_hour(self, signals: List[dict]) -> List[dict]:
        """
        Signals generated per UTC hour — useful to find high-alpha periods.
        Returns 24 rows (one per hour), even if count is 0.
        """
        counts: Dict[int, int]         = defaultdict(int)
        wins:   Dict[int, int]         = defaultdict(int)
        pnl:    Dict[int, float]       = defaultdict(float)

        for s in signals:
            gen = s.get("generated_at", "")
            try:
                dt = datetime.fromisoformat(str(gen)[:19])
                h  = dt.hour
            except (ValueError, TypeError):
                continue

            counts[h] += 1
            if s.get("status") == "WIN":
                wins[h] += 1
            pnl[h] += _safe_float(s.get("pnl_usd"))

        rows = []
        for h in range(24):
            c     = counts[h]
            w     = wins[h]
            wr    = round(w / c * 100, 1) if c else 0.0
            rows.append({
                "hour":         h,
                "label":        f"{h:02d}:00 UTC",
                "count":        c,
                "wins":         w,
                "win_rate_pct": wr,
                "total_pnl":    round(pnl[h], 2),
            })
        return rows

    # ── IV Rank performance buckets ───────────────────────────────────────

    def by_iv_rank(self, signals: List[dict]) -> List[dict]:
        """
        Bucket signals by DVOL rank at entry into quintiles (0-20, 20-40, …, 80-100).
        High IV rank = sell premium; low IV rank = buy options.
        """
        buckets: Dict[str, List[dict]] = defaultdict(list)
        labels = ["0–20", "20–40", "40–60", "60–80", "80–100"]

        for s in signals:
            rank = _safe_float(s.get("dvol_rank_30d"), -1)
            if rank < 0:
                continue
            idx = min(int(rank // 20), 4)
            buckets[labels[idx]].append(s)

        rows = []
        for label in labels:
            group = buckets.get(label, [])
            stats = _win_loss_stats(group)
            stats["iv_rank_bucket"] = label
            rows.append(stats)

        return rows

    # ── DTE performance buckets ───────────────────────────────────────────

    def by_dte(self, signals: List[dict]) -> List[dict]:
        """
        Bucket signals by Days-To-Expiry: <7, 7-14, 14-30, 30-60, >60.
        """
        buckets: Dict[str, List[dict]] = defaultdict(list)
        dte_ranges = [
            ("<7",   0,    7),
            ("7-14", 7,   14),
            ("14-30",14,  30),
            ("30-60",30,  60),
            (">60",  60, 999),
        ]

        for s in signals:
            dte = _safe_float(s.get("dte"), -1)
            if dte < 0:
                continue
            for label, lo, hi in dte_ranges:
                if lo <= dte < hi:
                    buckets[label].append(s)
                    break

        rows = []
        for label, *_ in dte_ranges:
            group = buckets.get(label, [])
            stats = _win_loss_stats(group)
            stats["dte_bucket"] = label
            rows.append(stats)

        return rows

    # ── Score correlation ─────────────────────────────────────────────────

    def score_correlation(self, signals: List[dict]) -> dict:
        """
        Compute Pearson correlation between signal score and trade outcome (1=win, 0=loss).
        Also returns score quintile win-rates for Chart.js.
        """
        pairs = []
        for s in signals:
            score  = _safe_float(s.get("score"), -1)
            status = s.get("status", "")
            if score < 0 or status not in ("WIN", "LOSS"):
                continue
            pairs.append((score, 1 if status == "WIN" else 0))

        if len(pairs) < 5:
            return {"correlation": None, "note": "Insufficient data (<5 decided trades)", "quintiles": []}

        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
        n  = len(xs)
        mx = sum(xs) / n
        my = sum(ys) / n
        cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / n
        sx  = (sum((x - mx) ** 2 for x in xs) / n) ** 0.5
        sy  = (sum((y - my) ** 2 for y in ys) / n) ** 0.5
        corr = cov / (sx * sy) if sx * sy > 0 else 0.0

        # Quintile win-rates
        pairs.sort(key=lambda p: p[0])
        chunk = max(1, len(pairs) // 5)
        quintiles = []
        for i in range(5):
            slice_ = pairs[i * chunk: (i + 1) * chunk]
            lo = slice_[0][0]
            hi = slice_[-1][0]
            wr = sum(p[1] for p in slice_) / len(slice_)
            quintiles.append({
                "label":        f"{lo:.0f}–{hi:.0f}",
                "win_rate_pct": round(wr * 100, 1),
                "count":        len(slice_),
            })

        return {
            "correlation": round(corr, 4),
            "interpretation": (
                "Strong positive" if corr > 0.5 else
                "Moderate positive" if corr > 0.25 else
                "Weak" if corr > -0.1 else
                "Negative — score may need recalibration"
            ),
            "sample_size": n,
            "quintiles":   quintiles,
        }

    # ── Full analytics bundle ─────────────────────────────────────────────

    def full_bundle(self, signals: List[dict]) -> dict:
        """
        Compute all analytics in one pass and return a single JSON-safe dict.
        This is the payload for GET /api/analytics/summary.
        """
        return {
            "computed_at":       datetime.now(UTC).isoformat(),
            "total_signals":     len(signals),
            "overall":           _win_loss_stats(signals),
            "by_strategy":       self.by_strategy(signals),
            "by_grade":          self.by_grade(signals),
            "by_hour":           self.by_hour(signals),
            "by_iv_rank":        self.by_iv_rank(signals),
            "by_dte":            self.by_dte(signals),
            "score_correlation": self.score_correlation(signals),
        }
