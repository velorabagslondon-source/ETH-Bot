"""
app/monitoring/metrics.py

Feature 14 — Prometheus-Compatible Metrics Exporter
====================================================

Exposes a /metrics endpoint in the Prometheus text exposition format
(version 0.0.4). Compatible with any Prometheus scraper, Grafana,
Victoria Metrics, or similar observability stack.

No external dependencies — metrics are derived from the shared
dashboard state, eliminating double-computation.

Exposed metrics:
    ethbot_eth_spot_usd                  gauge
    ethbot_dvol_current                  gauge
    ethbot_dvol_rank_30d                 gauge (0-100)
    ethbot_signal_total{grade}           counter
    ethbot_signal_active                 gauge
    ethbot_trade_win_rate                gauge (0-1)
    ethbot_trade_total{outcome}          counter
    ethbot_trade_pnl_usd_total           gauge (cumulative)
    ethbot_trade_expectancy_usd          gauge
    ethbot_trade_profit_factor           gauge
    ethbot_trade_max_drawdown_usd        gauge
    ethbot_portfolio_open_trades         gauge
    ethbot_portfolio_daily_premium_usd   gauge
    ethbot_portfolio_loss_streak         gauge
    ethbot_event_risk_active             gauge (0/1)
    ethbot_scan_age_seconds              gauge
    ethbot_uptime_seconds                gauge
    ethbot_process_memory_rss_bytes      gauge
    ethbot_process_cpu_percent           gauge

Endpoint: GET /metrics  (no auth by default; protected by API key if API_KEY set)

Scrape config example (prometheus.yml):
    scrape_configs:
      - job_name: eth_signal_bot
        static_configs:
          - targets: ['localhost:8080']
        metrics_path: /metrics
        bearer_token: <your API_KEY>
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any, List, Optional, Tuple

from app.logger import get_logger

log = get_logger("metrics")
UTC = timezone.utc

_METRIC_PREFIX = "ethbot"


# ── Prometheus text format helpers ─────────────────────────────────────────

def _label_str(labels: dict) -> str:
    if not labels:
        return ""
    parts = [f'{k}="{v}"' for k, v in labels.items()]
    return "{" + ",".join(parts) + "}"


def _gauge(name: str, value: Any, help_: str, labels: Optional[dict] = None) -> str:
    lbl  = _label_str(labels or {})
    full = f"{_METRIC_PREFIX}_{name}"
    lines = [
        f"# HELP {full} {help_}",
        f"# TYPE {full} gauge",
        f"{full}{lbl} {_fmt_val(value)}",
    ]
    return "\n".join(lines)


def _counter(name: str, rows: List[Tuple[dict, Any]], help_: str) -> str:
    full = f"{_METRIC_PREFIX}_{name}"
    lines = [
        f"# HELP {full} {help_}",
        f"# TYPE {full} counter",
    ]
    for labels, value in rows:
        lbl = _label_str(labels)
        lines.append(f"{full}{lbl} {_fmt_val(value)}")
    return "\n".join(lines)


def _fmt_val(v: Any) -> str:
    if v is None:
        return "0"
    if isinstance(v, bool):
        return "1" if v else "0"
    try:
        f = float(v)
        if f == float("inf"):
            return "+Inf"
        return f"{f:.6g}"
    except (TypeError, ValueError):
        return "0"


# ── Metrics collection ─────────────────────────────────────────────────────

class MetricsCollector:
    """
    Converts dashboard state dict into a Prometheus text exposition string.
    Instantiate once; call collect(state) on each scrape request.
    """

    def __init__(self, start_time: Optional[float] = None) -> None:
        self._start_time = start_time or time.time()

    def collect(self, state: dict) -> str:
        """Build and return the full Prometheus metrics text payload."""
        perf      = state.get("performance", {}) or {}
        portfolio = state.get("portfolio", {}) or {}
        signals   = state.get("recent_signals", []) or []

        blocks: List[str] = []

        # ── Market ────────────────────────────────────────────────────
        blocks.append(_gauge(
            "eth_spot_usd", state.get("eth_spot", 0),
            "Current ETH spot price in USD",
        ))
        blocks.append(_gauge(
            "dvol_current", state.get("dvol_current", 0),
            "Current Deribit ETH volatility index (DVOL)",
        ))
        blocks.append(_gauge(
            "dvol_rank_30d", state.get("dvol_rank", 0),
            "30-day DVOL percentile rank (0-100)",
        ))

        # ── Signals ───────────────────────────────────────────────────
        grade_counts: dict = {}
        active_count = 0
        for s in signals:
            g = s.get("grade", "unknown")
            grade_counts[g] = grade_counts.get(g, 0) + 1
            if s.get("status") == "ACTIVE":
                active_count += 1

        blocks.append(_counter(
            "signal_total",
            [({" grade": g}, cnt) for g, cnt in grade_counts.items()],
            "Total signals generated, partitioned by grade",
        ))
        blocks.append(_gauge(
            "signal_active", active_count,
            "Number of currently active signals",
        ))

        # ── Performance ───────────────────────────────────────────────
        blocks.append(_gauge(
            "trade_win_rate", perf.get("win_rate", 0),
            "Trade win rate (0-1)",
        ))
        total   = perf.get("total_trades", 0)
        wins    = perf.get("wins", 0)
        losses  = perf.get("losses", 0)
        bes     = perf.get("breakevens", 0)
        blocks.append(_counter(
            "trade_total",
            [
                ({"outcome": "win"},       wins),
                ({"outcome": "loss"},      losses),
                ({"outcome": "breakeven"}, bes),
                ({"outcome": "total"},     total),
            ],
            "Cumulative trade count by outcome",
        ))
        blocks.append(_gauge(
            "trade_pnl_usd_total", perf.get("total_pnl_usd", 0),
            "Cumulative paper-trade PnL in USD",
        ))
        blocks.append(_gauge(
            "trade_expectancy_usd", perf.get("expectancy_usd", 0),
            "Expected PnL per trade in USD",
        ))
        blocks.append(_gauge(
            "trade_profit_factor", perf.get("profit_factor", 0),
            "Gross profit / gross loss ratio",
        ))
        blocks.append(_gauge(
            "trade_max_drawdown_usd", perf.get("max_drawdown_usd", 0),
            "Maximum peak-to-trough drawdown in USD",
        ))

        # ── Portfolio ────────────────────────────────────────────────
        blocks.append(_gauge(
            "portfolio_open_trades", portfolio.get("open_trades", 0),
            "Number of currently open paper trades",
        ))
        blocks.append(_gauge(
            "portfolio_daily_premium_usd", portfolio.get("daily_premium", 0),
            "Daily premium collected/spent in USD",
        ))
        blocks.append(_gauge(
            "portfolio_loss_streak", portfolio.get("loss_streak", 0),
            "Current consecutive loss streak",
        ))

        # ── Event / risk ──────────────────────────────────────────────
        blocks.append(_gauge(
            "event_risk_active", 1 if state.get("event_risk_active") else 0,
            "1 if event-risk gate is currently blocking new signals",
        ))

        # ── Scan freshness ────────────────────────────────────────────
        last_scan = state.get("last_scan")
        scan_age  = 0.0
        if last_scan:
            try:
                ts = datetime.fromisoformat(str(last_scan)[:19]).replace(tzinfo=UTC)
                scan_age = (datetime.now(UTC) - ts).total_seconds()
            except Exception:
                pass
        blocks.append(_gauge(
            "scan_age_seconds", scan_age,
            "Seconds since the last completed scan",
        ))

        # ── Process ───────────────────────────────────────────────────
        uptime = time.time() - self._start_time
        blocks.append(_gauge(
            "uptime_seconds", uptime,
            "Process uptime in seconds",
        ))

        rss_bytes = cpu_pct = 0.0
        try:
            import psutil, os as _os
            proc     = psutil.Process(_os.getpid())
            rss_bytes = proc.memory_info().rss
            cpu_pct   = proc.cpu_percent(interval=0.05)
        except Exception:
            pass

        blocks.append(_gauge(
            "process_memory_rss_bytes", rss_bytes,
            "Resident set size of the bot process in bytes",
        ))
        blocks.append(_gauge(
            "process_cpu_percent", cpu_pct,
            "CPU usage of the bot process in percent",
        ))

        # ── v5: Alert metrics ──────────────────────────────────────────
        try:
            from app.alerts.alert_manager import alert_manager as _am
            stats = _am.get_stats()
            blocks.append(_gauge(
                "alerts_total",
                stats.get("total", 0),
                "Total alerts fired since bot start",
            ))
            by_sev = stats.get("by_severity", {})
            rows_sev = [
                ({"severity": sev}, cnt)
                for sev, cnt in by_sev.items()
            ]
            if rows_sev:
                blocks.append(_counter(
                    "alerts_by_severity_total",
                    rows_sev,
                    "Alert count broken down by severity level",
                ))
            by_rule = stats.get("by_rule", {})
            rows_rule = [
                ({"rule": rule}, cnt)
                for rule, cnt in by_rule.items()
            ]
            if rows_rule:
                blocks.append(_counter(
                    "alerts_by_rule_total",
                    rows_rule,
                    "Alert count broken down by rule name",
                ))
        except Exception:
            pass

        # ── v5: Regime metrics ─────────────────────────────────────────
        try:
            from app.engine.regime_tracker import get_regime_tracker as _grt
            rt_current = _grt().get_current()
            dur = rt_current.get("duration_minutes") or 0.0
            blocks.append(_gauge(
                "regime_duration_minutes",
                dur,
                "Minutes the current regime has been active",
            ))
            blocks.append(_gauge(
                "regime_transitions_total",
                rt_current.get("transitions_logged", 0),
                "Total regime transitions logged since bot start",
            ))
            align = rt_current.get("alignment_score", 0.0)
            blocks.append(_gauge(
                "regime_alignment_score",
                align,
                "Multi-TF regime alignment score 0-1",
            ))
        except Exception:
            pass

        # ── v5: Trading pause flag ─────────────────────────────────────
        try:
            from app.bot.handlers_admin import is_trading_paused as _itp
            blocks.append(_gauge(
                "trading_paused",
                1 if _itp() else 0,
                "1 if signal dispatch is paused by admin, 0 otherwise",
            ))
        except Exception:
            pass

        return "\n\n".join(blocks) + "\n"


# ── Module-level singleton ─────────────────────────────────────────────────
# Imported by routes.py and passed the shared start_time from app.py
_collector: Optional[MetricsCollector] = None


def get_collector(start_time: Optional[float] = None) -> MetricsCollector:
    global _collector
    if _collector is None:
        _collector = MetricsCollector(start_time=start_time)
    return _collector
