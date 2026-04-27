"""
app/engine/quick_backtester.py

Feature 18 — Quick Backtester
===============================

Runs a fast, in-memory backtest over the existing signal history by
filtering signals through user-specified parameter combinations and
computing performance metrics on the resulting subset.

This is *not* a full event-driven backtester — it replays recorded
signals, not raw market data.  It answers the question: "What would my
P&L look like if I had only traded A+ signals when DVOL rank > 60?"

Endpoint powered by this module:
    POST /api/backtest          — run a backtest with given filters
    GET  /api/backtest/presets  — return a list of built-in filter presets

Request body (POST /api/backtest):
    {
      "grade_filter":      ["A+", "A"],          # omit = all grades
      "bias_filter":       ["BULLISH"],           # omit = all biases
      "regime_filter":     ["HIGH_VOL"],          # omit = all regimes
      "dvol_rank_min":     50.0,                  # 0-100, omit = 0
      "dvol_rank_max":     100.0,                 # 0-100, omit = 100
      "score_min":         60.0,                  # signal score, omit = 0
      "strategy_filter":   ["put_spread"],        # omit = all strategies
      "max_loss_streak":   3                      # skip after N consecutive losses
    }

Response shape:
    {
      "trades":            42,
      "wins":              29,
      "losses":            13,
      "win_rate":          0.69,
      "total_pnl":         920.50,
      "avg_pnl":           21.92,
      "max_drawdown":      -180.00,
      "sharpe":            1.43,
      "profit_factor":     2.8,
      "equity_curve":      [0, 45.2, 90.1, …],   # cumulative PnL per trade
      "filter_summary":    { … },
      "generated_at":      "…"
    }

Usage:
    from app.engine.quick_backtester import QuickBacktester
    bt = QuickBacktester()
    result = bt.run(signals=state["recent_signals"], filters={…})
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.logger import get_logger

log = get_logger("quick_backtester")
UTC = timezone.utc

# Built-in presets
BACKTEST_PRESETS: List[dict] = [
    {
        "name":        "A+ Only",
        "description": "Only take A+ graded signals",
        "filters":     {"grade_filter": ["A+"]},
    },
    {
        "name":        "High Conviction Bullish",
        "description": "A/A+ signals with bullish bias in high IV",
        "filters": {
            "grade_filter":   ["A+", "A"],
            "bias_filter":    ["BULLISH"],
            "dvol_rank_min":  60.0,
        },
    },
    {
        "name":        "Conservative (Score ≥ 70)",
        "description": "Only signals scoring 70 or above",
        "filters":     {"score_min": 70.0},
    },
    {
        "name":        "Normal Regime Only",
        "description": "Trade only in NORMAL volatility regime",
        "filters":     {"regime_filter": ["NORMAL"]},
    },
    {
        "name":        "All Signals (Baseline)",
        "description": "Unfiltered baseline performance",
        "filters":     {},
    },
]


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


class QuickBacktester:
    """In-memory backtester that filters historical signals and computes stats."""

    # ── Public API ──────────────────────────────────────────────────────────

    def run(self, signals: List[dict], filters: dict) -> dict:
        """
        Run a backtest.

        Parameters
        ----------
        signals : list[dict]
            All signals from dashboard state (including pending ones).
        filters : dict
            Filter criteria (see module docstring for keys).

        Returns
        -------
        dict — see module docstring for shape.
        """
        # Only evaluate closed signals
        closed = [
            s for s in signals
            if str(s.get("status") or "").upper() in ("WIN", "LOSS", "BREAKEVEN", "BE")
        ]

        # Apply filters
        filtered = self._apply_filters(closed, filters)

        if not filtered:
            return self._empty_result(filters)

        # Apply max loss streak circuit breaker
        max_streak = int(filters.get("max_loss_streak", 9999))
        filtered   = self._apply_streak_breaker(filtered, max_streak)

        # Compute metrics
        pnl_series = [_safe_float(s.get("pnl_usd")) for s in filtered]
        equity     = self._equity_curve(pnl_series)

        wins       = sum(1 for s in filtered if str(s.get("status","")).upper() == "WIN")
        losses     = sum(1 for s in filtered if str(s.get("status","")).upper() == "LOSS")
        decided    = wins + losses
        win_rate   = wins / decided if decided else 0.0
        total_pnl  = sum(pnl_series)
        avg_pnl    = total_pnl / len(pnl_series) if pnl_series else 0.0
        max_dd     = self._max_drawdown(equity)
        sharpe     = self._sharpe(pnl_series)
        win_pnls   = [p for p in pnl_series if p > 0]
        loss_pnls  = [p for p in pnl_series if p < 0]
        gp         = sum(win_pnls)
        gl         = abs(sum(loss_pnls))
        pf         = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)

        return {
            "trades":          len(filtered),
            "wins":            wins,
            "losses":          losses,
            "win_rate":        round(win_rate, 4),
            "total_pnl":       round(total_pnl, 2),
            "avg_pnl":         round(avg_pnl, 2),
            "max_drawdown":    round(max_dd, 2),
            "sharpe":          round(sharpe, 3),
            "profit_factor":   min(pf, 99.0),
            "equity_curve":    [round(v, 2) for v in equity],
            "filter_summary":  self._filter_summary(filters),
            "source_signals":  len(closed),
            "generated_at":    datetime.now(UTC).isoformat(),
        }

    def get_presets(self) -> List[dict]:
        return BACKTEST_PRESETS

    # ── Private helpers ─────────────────────────────────────────────────────

    def _apply_filters(self, signals: List[dict], f: dict) -> List[dict]:
        grade_filter    = [g.upper() for g in f.get("grade_filter", [])]
        bias_filter     = [b.upper() for b in f.get("bias_filter", [])]
        regime_filter   = [r.upper() for r in f.get("regime_filter", [])]
        strategy_filter = [s.lower() for s in f.get("strategy_filter", [])]
        dvol_min  = float(f.get("dvol_rank_min", 0.0))
        dvol_max  = float(f.get("dvol_rank_max", 100.0))
        score_min = float(f.get("score_min", 0.0))

        result = []
        for s in signals:
            grade    = str(s.get("grade")    or "").upper()
            bias     = str(s.get("bias")     or "").upper()
            regime   = str(s.get("regime")   or "").upper()
            strategy = str(s.get("strategy") or "").lower()
            dvol_r   = _safe_float(s.get("dvol_rank_30d"), 50.0)
            score    = _safe_float(s.get("score"), 0.0)

            if grade_filter    and grade    not in grade_filter:    continue
            if bias_filter     and bias     not in bias_filter:     continue
            if regime_filter   and regime   not in regime_filter:   continue
            if strategy_filter and strategy not in strategy_filter: continue
            if dvol_r < dvol_min or dvol_r > dvol_max:             continue
            if score  < score_min:                                  continue

            result.append(s)

        # Sort chronologically
        def _ts(sig: dict) -> str:
            return str(sig.get("generated_at") or sig.get("created_at") or "")

        result.sort(key=_ts)
        return result

    def _apply_streak_breaker(
        self, signals: List[dict], max_streak: int
    ) -> List[dict]:
        if max_streak >= 9999:
            return signals
        result   = []
        streak   = 0
        skipping = False
        for s in signals:
            status = str(s.get("status") or "").upper()
            if skipping:
                if status != "LOSS":
                    skipping = False
                    streak   = 0
                else:
                    continue
            result.append(s)
            if status == "LOSS":
                streak += 1
                if streak >= max_streak:
                    skipping = True
            else:
                streak = 0
        return result

    @staticmethod
    def _equity_curve(pnl_series: List[float]) -> List[float]:
        curve = []
        running = 0.0
        for p in pnl_series:
            running += p
            curve.append(running)
        return curve

    @staticmethod
    def _max_drawdown(equity: List[float]) -> float:
        if not equity:
            return 0.0
        peak = equity[0]
        max_dd = 0.0
        for v in equity:
            if v > peak:
                peak = v
            dd = v - peak
            if dd < max_dd:
                max_dd = dd
        return max_dd

    @staticmethod
    def _sharpe(pnl_series: List[float], rf: float = 0.0) -> float:
        if len(pnl_series) < 2:
            return 0.0
        n     = len(pnl_series)
        mean  = sum(pnl_series) / n
        var   = sum((x - mean) ** 2 for x in pnl_series) / (n - 1)
        std   = math.sqrt(var) if var > 0 else 0.0
        return (mean - rf) / std if std > 0 else 0.0

    @staticmethod
    def _empty_result(filters: dict) -> dict:
        return {
            "trades":         0,
            "wins":           0,
            "losses":         0,
            "win_rate":       0.0,
            "total_pnl":      0.0,
            "avg_pnl":        0.0,
            "max_drawdown":   0.0,
            "sharpe":         0.0,
            "profit_factor":  0.0,
            "equity_curve":   [],
            "filter_summary": filters,
            "source_signals": 0,
            "generated_at":   datetime.now(UTC).isoformat(),
        }

    @staticmethod
    def _filter_summary(f: dict) -> dict:
        return {
            "grades":      f.get("grade_filter", []) or ["ALL"],
            "biases":      f.get("bias_filter", []) or ["ALL"],
            "regimes":     f.get("regime_filter", []) or ["ALL"],
            "dvol_range":  [f.get("dvol_rank_min", 0), f.get("dvol_rank_max", 100)],
            "score_min":   f.get("score_min", 0),
            "strategies":  f.get("strategy_filter", []) or ["ALL"],
            "max_streak":  f.get("max_loss_streak", "∞"),
        }
