"""
app/analytics/rolling_stats.py

v5 Power Upgrade — Rolling Performance Window Analytics
========================================================

Computes risk-adjusted performance metrics over configurable rolling
windows (7 d, 30 d, all-time) from the flat signal list stored in
dashboard state.

Metrics produced per window:
    trades, wins, losses, breakevens
    win_rate        — wins / decided
    total_pnl       — sum of pnl_usd for closed trades
    avg_pnl         — per-trade average
    max_drawdown    — largest peak-to-trough in the cumulative equity curve
    sharpe          — annualised Sharpe ratio (assume 252 trading days, √252)
    sortino         — annualised Sortino ratio (downside-deviation denominator)
    profit_factor   — gross_profit / gross_loss
    avg_hold_hours  — average trade duration
    best_trade      — max single trade PnL
    worst_trade     — min single trade PnL
    equity_curve    — cumulative PnL list, newest first

Endpoint powered by this module (registered in routes.py):
    GET /api/performance/rolling    — all three windows side-by-side

Response shape:
    {
      "windows": {
        "7d":      { …metrics… },
        "30d":     { …metrics… },
        "all":     { …metrics… }
      },
      "best_window": "30d",         // highest total_pnl
      "generated_at": "…"
    }

Usage:
    from app.analytics.rolling_stats import RollingStats
    engine = RollingStats()
    result = engine.compute(state["recent_signals"])
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple

from app.logger import get_logger

log = get_logger("rolling_stats")
UTC = timezone.utc

_WINDOWS: List[Tuple[str, Optional[timedelta]]] = [
    ("7d",  timedelta(days=7)),
    ("30d", timedelta(days=30)),
    ("all", None),
]

_ANNUALISE = math.sqrt(252)  # daily Sharpe annualisation factor


def _safe_float(v: Any, d: float = 0.0) -> float:
    try:
        return float(v) if v is not None else d
    except (TypeError, ValueError):
        return d


def _parse_dt(v: Any) -> Optional[datetime]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    try:
        dt = datetime.fromisoformat(str(v))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except (ValueError, TypeError):
        return None


def _max_drawdown(equity: List[float]) -> float:
    """Return max drawdown (negative number) from an equity curve list."""
    if not equity:
        return 0.0
    peak = equity[0]
    max_dd = 0.0
    for val in equity:
        if val > peak:
            peak = val
        dd = val - peak
        if dd < max_dd:
            max_dd = dd
    return max_dd


def _sharpe(pnl_list: List[float]) -> float:
    """Annualised Sharpe (risk-free = 0)."""
    n = len(pnl_list)
    if n < 2:
        return 0.0
    mean = sum(pnl_list) / n
    variance = sum((x - mean) ** 2 for x in pnl_list) / (n - 1)
    std = math.sqrt(variance) if variance > 0 else 0.0
    if std == 0:
        return 0.0
    return (mean / std) * _ANNUALISE


def _sortino(pnl_list: List[float]) -> float:
    """Annualised Sortino (downside deviation denominator)."""
    n = len(pnl_list)
    if n < 2:
        return 0.0
    mean = sum(pnl_list) / n
    downside = [x for x in pnl_list if x < 0]
    if not downside:
        return float("inf") if mean > 0 else 0.0
    dsq = sum(x ** 2 for x in downside) / n
    downside_std = math.sqrt(dsq)
    if downside_std == 0:
        return 0.0
    return (mean / downside_std) * _ANNUALISE


def _compute_window(signals: List[dict]) -> dict:
    """Compute all metrics for a pre-filtered slice of signals."""
    closed = [s for s in signals if s.get("status") in ("WIN", "LOSS", "BREAKEVEN", "BE")]
    decided = [s for s in closed if s.get("status") in ("WIN", "LOSS")]

    wins       = sum(1 for s in decided if s.get("status") == "WIN")
    losses     = sum(1 for s in decided if s.get("status") == "LOSS")
    breakevens = sum(1 for s in closed if s.get("status") in ("BREAKEVEN", "BE"))

    pnl_list   = [_safe_float(s.get("pnl_usd")) for s in closed]
    win_pnls   = [p for p in pnl_list if p > 0]
    loss_pnls  = [p for p in pnl_list if p < 0]

    total_pnl  = sum(pnl_list)
    avg_pnl    = total_pnl / len(pnl_list) if pnl_list else 0.0
    win_rate   = wins / len(decided) if decided else 0.0

    gross_profit = sum(win_pnls)
    gross_loss   = abs(sum(loss_pnls))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (
        float("inf") if gross_profit > 0 else 0.0
    )

    # Build equity curve (oldest → newest)
    equity: List[float] = []
    running = 0.0
    for s in sorted(closed, key=lambda x: str(x.get("generated_at", ""))):
        running += _safe_float(s.get("pnl_usd"))
        equity.append(round(running, 2))

    max_dd = _max_drawdown(equity)

    # Hold time
    hold_hours_list: List[float] = []
    for s in closed:
        entry_dt = _parse_dt(s.get("generated_at"))
        close_dt = _parse_dt(s.get("closed_at") or s.get("updated_at"))
        if entry_dt and close_dt:
            h = (close_dt - entry_dt).total_seconds() / 3600
            if 0 < h < 2400:
                hold_hours_list.append(h)

    avg_hold = sum(hold_hours_list) / len(hold_hours_list) if hold_hours_list else 0.0

    return {
        "trades":          len(closed),
        "wins":            wins,
        "losses":          losses,
        "breakevens":      breakevens,
        "win_rate":        round(win_rate, 4),
        "total_pnl":       round(total_pnl, 2),
        "avg_pnl":         round(avg_pnl, 2),
        "max_drawdown":    round(max_dd, 2),
        "sharpe":          round(_sharpe(pnl_list), 3),
        "sortino":         round(_sortino(pnl_list), 3) if not math.isinf(_sortino(pnl_list)) else 99.9,
        "profit_factor":   round(profit_factor, 3) if not math.isinf(profit_factor) else 99.9,
        "avg_hold_hours":  round(avg_hold, 2),
        "best_trade":      round(max(pnl_list), 2) if pnl_list else 0.0,
        "worst_trade":     round(min(pnl_list), 2) if pnl_list else 0.0,
        "equity_curve":    equity,
        "open_signals":    len(signals) - len(closed),
    }


class RollingStats:
    """
    Stateless analytics engine.
    Instantiate once; call compute() on every request.
    """

    def compute(self, signals: List[dict]) -> dict:
        now = datetime.now(UTC)
        results: Dict[str, dict] = {}

        for label, delta in _WINDOWS:
            if delta is not None:
                cutoff = now - delta
                subset = [
                    s for s in signals
                    if (_parse_dt(s.get("generated_at")) or datetime.min.replace(tzinfo=UTC)) >= cutoff
                ]
            else:
                subset = list(signals)

            results[label] = _compute_window(subset)

        # Best window by total PnL (only closed-trade windows)
        best_window = max(results, key=lambda w: results[w].get("total_pnl", -9e9))

        return {
            "windows":      results,
            "best_window":  best_window,
            "generated_at": now.isoformat(),
        }

    def format_telegram(self, signals: List[dict]) -> str:
        """Compact multi-window summary for Telegram."""
        result = self.compute(signals)
        windows = result.get("windows", {})
        lines = [
            "📈 *Rolling Performance*",
            "━━━━━━━━━━━━━━━━━━━━━━",
        ]

        for label in ("7d", "30d", "all"):
            w = windows.get(label, {})
            t  = w.get("trades", 0)
            wr = w.get("win_rate", 0.0) * 100
            pnl= w.get("total_pnl", 0.0)
            sh = w.get("sharpe", 0.0)
            dd = w.get("max_drawdown", 0.0)
            pf = w.get("profit_factor", 0.0)

            pnl_sign = "+" if pnl >= 0 else ""
            label_map = {"7d": "7 Days", "30d": "30 Days", "all": "All Time"}

            lines += [
                f"",
                f"📅 *{label_map[label]}*",
                f"  Trades: {t}  WR: {wr:.0f}%  PnL: {pnl_sign}${pnl:.0f}",
                f"  Sharpe: {sh:.2f}  MaxDD: ${dd:.0f}  PF: {pf:.2f}",
            ]

        return "\n".join(lines)
