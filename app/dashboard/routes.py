"""
app/dashboard/routes.py

Flask routes — HTML dashboard + JSON API endpoints.

Premium Features:
  1.  SSE Live Updates          /api/stream
  2.  Signal Detail Modal       JS + /api/signals/<id>
  3.  PnL Equity Curve          Chart.js + /api/equity_curve
  4.  CSV / JSON Export         /api/export/signals.csv | .json
  5.  Telegram /signals cmd     (handlers_user.py)
  6.  Telegram /risk cmd        (handlers_user.py)
  7.  API Key Authentication    Bearer token via API_KEY env var
  8.  Dark / Light Mode Toggle  CSS + localStorage
  9.  Detailed Health Endpoint  /api/health/detailed (psutil)
  10. Webhook Dispatcher        app/utils/webhook.py
"""
from __future__ import annotations

import csv
import io
import json
import os
import time
from datetime import datetime, timezone
from functools import wraps

from flask import Flask, Response, jsonify, abort, request, stream_with_context

from app.dashboard.app import _dashboard_state, _start_time
from app.logger import get_logger

# ── Premium feature imports ────────────────────────────────────────────────
from app.dashboard.rate_limiter import rate_limit, rate_limit_export, get_rate_limit_stats  # Feature 11
from app.analytics.signal_analytics import SignalAnalytics                                   # Feature 12
from app.alerts.alert_manager import alert_manager                                           # Feature 13
from app.monitoring.metrics import get_collector                                             # Feature 14
from app.dashboard.admin_routes import register_admin_routes                                 # Feature 15
from app.analytics.signal_heatmap import SignalHeatmap                                       # Feature 16
from app.analytics.pnl_attribution import PnLAttribution                                    # Feature 17
from app.engine.quick_backtester import QuickBacktester                                      # Feature 18
from app.alerts.watchlist import WatchlistManager                                            # Feature 19
from app.engine.multi_tf_regime import MultiTFRegime                                         # Feature 20

_analytics         = SignalAnalytics()
_heatmap           = SignalHeatmap()       # Feature 16
_attribution       = PnLAttribution()     # Feature 17
_backtester        = QuickBacktester()    # Feature 18
_watchlist         = WatchlistManager()   # Feature 19
_multi_tf          = MultiTFRegime()      # Feature 20
_metrics_collector = get_collector(start_time=_start_time)

log = get_logger("dashboard_routes")
UTC = timezone.utc


# ── Feature 7: API Key Authentication ─────────────────────────────────────

def _require_api_key(f):
    """
    Optional Bearer-token auth.
    Disabled when API_KEY env var is empty or unset.
    Set header:  Authorization: Bearer <your_key>
    """
    @wraps(f)
    def _decorated(*args, **kwargs):
        api_key = os.environ.get("API_KEY", "").strip()
        if not api_key:
            return f(*args, **kwargs)
        auth = request.headers.get("Authorization", "")
        if auth != f"Bearer {api_key}":
            return jsonify({"error": "Unauthorized",
                            "hint": "Header: Authorization: Bearer <API_KEY>"}), 401
        return f(*args, **kwargs)
    return _decorated


def _fmt_uptime(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h}h {m}m {s}s"
    if m > 0:
        return f"{m}m {s}s"
    return f"{s}s"


# ── Route registration ─────────────────────────────────────────────────────

def register_routes(app: Flask) -> None:  # noqa: C901

    # ── HTML dashboard ─────────────────────────────────────────────────────

    @app.route("/")
    def index() -> Response:
        return Response(_build_html(), mimetype="text/html")

    # ── Feature 1: SSE Live Updates ────────────────────────────────────────

    @app.route("/api/stream")
    def sse_stream():
        """Server-Sent Events: pushes live market + portfolio data every 5 s."""
        def _gen():
            try:
                while True:
                    st   = _dashboard_state
                    port = st.get("portfolio", {})
                    payload = {
                        "eth_spot":      st.get("eth_spot", 0.0),
                        "dvol_rank":     st.get("dvol_rank", 0.0),
                        "dvol_current":  st.get("dvol_current", 0.0),
                        "last_scan":     str(st.get("last_scan", ""))[:19],
                        "signal_count":  len(st.get("recent_signals", [])),
                        "open_trades":   port.get("open_trades", 0),
                        "daily_premium": port.get("daily_premium", 0.0),
                        "loss_streak":   port.get("loss_streak", 0),
                        "event_risk":    st.get("event_risk_active", False),
                    }
                    yield f"data: {json.dumps(payload)}\n\n"
                    time.sleep(5)
            except GeneratorExit:
                pass

        return Response(
            stream_with_context(_gen()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control":     "no-cache",
                "X-Accel-Buffering": "no",
                "Connection":        "keep-alive",
            },
        )

    # ── Standard JSON health ───────────────────────────────────────────────

    @app.route("/api/health")
    def health():
        return jsonify({"status": "ok", "service": "eth-signal-bot"})

    # ── Feature 9: Detailed System Health ─────────────────────────────────

    @app.route("/api/health/detailed")
    @_require_api_key
    def health_detailed():
        try:
            import psutil
            proc   = psutil.Process(os.getpid())
            mem    = proc.memory_info()
            cpu    = proc.cpu_percent(interval=0.1)
            mem_mb = round(mem.rss / 1024 / 1024, 1)
            vms_mb = round(mem.vms / 1024 / 1024, 1)
        except ImportError:
            mem_mb = vms_mb = cpu = -1

        uptime = time.time() - _start_time
        st     = _dashboard_state

        return jsonify({
            "status":         "ok",
            "service":        "eth-signal-bot",
            "uptime_seconds": round(uptime),
            "uptime_human":   _fmt_uptime(uptime),
            "memory_rss_mb":  mem_mb,
            "memory_vms_mb":  vms_mb,
            "cpu_percent":    cpu,
            "signals_cached": len(st.get("recent_signals", [])),
            "last_scan":      str(st.get("last_scan", ""))[:19],
            "event_risk":     st.get("event_risk_active", False),
            "paper_mode":     st.get("paper_mode", True),
            "timestamp":      datetime.now(UTC).isoformat(),
        })

    # ── Signals ────────────────────────────────────────────────────────────

    @app.route("/api/signals")
    @_require_api_key
    def get_signals():
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(signals[:20])

    @app.route("/api/signals/<signal_id>")
    @_require_api_key
    def get_signal(signal_id: str):
        for s in _dashboard_state.get("recent_signals", []):
            if s.get("signal_id") == signal_id:
                return jsonify(s)
        abort(404)

    # ── Performance / Portfolio / Market / Blocks ──────────────────────────

    @app.route("/api/performance")
    @_require_api_key
    def get_performance():
        perf = _dashboard_state.get("performance", {})
        return jsonify(perf or {"message": "No performance data yet"})

    @app.route("/api/portfolio")
    @_require_api_key
    def get_portfolio():
        return jsonify(_dashboard_state.get("portfolio", {}))

    @app.route("/api/market")
    @_require_api_key
    def get_market():
        return jsonify({
            "eth_spot":          _dashboard_state.get("eth_spot", 0.0),
            "dvol_rank_30d":     _dashboard_state.get("dvol_rank", 0.0),
            "dvol_current":      _dashboard_state.get("dvol_current", 0.0),
            "last_scan":         _dashboard_state.get("last_scan"),
            "event_risk_active": _dashboard_state.get("event_risk_active", False),
            "event_risk_reason": _dashboard_state.get("event_risk_reason"),
        })

    @app.route("/api/blocks")
    @_require_api_key
    def get_blocks():
        portfolio = _dashboard_state.get("portfolio", {})
        return jsonify({
            "stress_blocked":    portfolio.get("stress_blocked", False),
            "stress_reason":     portfolio.get("stress_reason"),
            "loss_streak":       portfolio.get("loss_streak", 0),
            "event_risk_active": _dashboard_state.get("event_risk_active", False),
            "event_risk_reason": _dashboard_state.get("event_risk_reason"),
        })

    # ── Feature 3: PnL Equity Curve ───────────────────────────────────────

    @app.route("/api/equity_curve")
    @_require_api_key
    def equity_curve():
        """
        Returns [{ts, cumulative_pnl}, ...] for Chart.js.
        The scheduler appends a point to pnl_history each time a trade closes.
        """
        return jsonify(_dashboard_state.get("pnl_history", []))

    # ── Feature 4: CSV / JSON Export ──────────────────────────────────────

    @app.route("/api/export/signals.csv")
    @_require_api_key
    @rate_limit_export()
    def export_signals_csv():
        signals = _dashboard_state.get("recent_signals", [])
        if not signals:
            return jsonify({"error": "No signals to export"}), 404

        fields = [
            "signal_id", "grade", "score", "instrument_name", "strategy",
            "option_type", "strike", "expiry_str", "dte", "status",
            "entry_price", "adjusted_entry_price", "target_1_price",
            "target_2_price", "stop_loss_price", "eth_spot",
            "mark_iv", "dvol_rank_30d", "bias", "regime",
            "unit_size_usd", "generated_at",
        ]
        buf = io.StringIO()
        w   = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for s in signals:
            w.writerow({k: s.get(k, "") for k in fields})

        return Response(
            buf.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=signals_export.csv"},
        )

    @app.route("/api/export/signals.json")
    @_require_api_key
    @rate_limit_export()
    def export_signals_json():
        signals = _dashboard_state.get("recent_signals", [])
        return Response(
            json.dumps(signals, indent=2, default=str),
            mimetype="application/json",
            headers={"Content-Disposition": "attachment; filename=signals_export.json"},
        )

    # ── Feature 11: Rate Limiter stats ─────────────────────────────────────
    # (Rate limiting is applied via @rate_limit() decorators throughout)
    # Admin-only endpoint to inspect current limiter state.

    @app.route("/api/rate_limit/stats")
    @_require_api_key
    def rate_limit_stats():
        """Returns current rate-limit bucket statistics."""
        return jsonify(get_rate_limit_stats())

    # ── Feature 12: Signal Analytics ──────────────────────────────────────

    @app.route("/api/analytics/summary")
    @_require_api_key
    @rate_limit(limit=20, window=60)
    def analytics_summary():
        """Full analytics bundle: by_strategy, by_grade, by_hour, score correlation."""
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_analytics.full_bundle(signals))

    @app.route("/api/analytics/by_strategy")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def analytics_by_strategy():
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_analytics.by_strategy(signals))

    @app.route("/api/analytics/by_grade")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def analytics_by_grade():
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_analytics.by_grade(signals))

    @app.route("/api/analytics/by_hour")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def analytics_by_hour():
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_analytics.by_hour(signals))

    @app.route("/api/analytics/iv_performance")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def analytics_iv_performance():
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_analytics.by_iv_rank(signals))

    @app.route("/api/analytics/dte_performance")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def analytics_dte_performance():
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_analytics.by_dte(signals))

    @app.route("/api/analytics/score_correlation")
    @_require_api_key
    @rate_limit(limit=20, window=60)
    def analytics_score_correlation():
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_analytics.score_correlation(signals))

    # ── Feature 13: Alert Manager ──────────────────────────────────────────

    @app.route("/api/alerts")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def alerts_log():
        """Recent alert log (last 100 entries)."""
        limit_n = min(int(request.args.get("limit", 100)), 200)
        severity = request.args.get("severity", "").upper()
        if severity:
            return jsonify(alert_manager.get_log_by_severity(severity))
        return jsonify(alert_manager.get_log(limit=limit_n))

    @app.route("/api/alerts/rules")
    @_require_api_key
    def alerts_rules_get():
        return jsonify(alert_manager.rules.to_dict())

    @app.route("/api/alerts/rules", methods=["POST"])
    @_require_api_key
    def alerts_rules_update():
        data = request.get_json(silent=True) or {}
        alert_manager.rules.update(data)
        return jsonify({"updated": data, "current": alert_manager.rules.to_dict()})

    @app.route("/api/alerts/webhook", methods=["POST"])
    @_require_api_key
    def alerts_webhook_add():
        data = request.get_json(silent=True) or {}
        url  = (data.get("url") or "").strip()
        if not url.startswith("http"):
            return jsonify({"error": "Invalid URL — must start with http"}), 400
        alert_manager.add_webhook(url)
        return jsonify({"registered": url, "all_webhooks": alert_manager.list_webhooks()})

    @app.route("/api/alerts/webhook", methods=["DELETE"])
    @_require_api_key
    def alerts_webhook_remove():
        data = request.get_json(silent=True) or {}
        url  = (data.get("url") or "").strip()
        removed = alert_manager.remove_webhook(url)
        return jsonify({"removed": removed, "url": url})

    # ── Feature 14: Prometheus Metrics ─────────────────────────────────────

    @app.route("/metrics")
    @_require_api_key
    def prometheus_metrics():
        """
        Prometheus text exposition format — scrape with your Prometheus server.
        Add to prometheus.yml:
            metrics_path: /metrics
            bearer_token: <API_KEY>
        """
        text = _metrics_collector.collect(_dashboard_state)
        return Response(
            text,
            mimetype="text/plain; version=0.0.4; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    # ── Feature 15: Admin Control Panel ────────────────────────────────────
    # Registers /admin/* routes with strict auth (always requires API_KEY).

    register_admin_routes(
        app,
        dashboard_state_fn=lambda: _dashboard_state,
    )

    # ── NEW PAGES: /trades /settings /events /logs + APIs ──────────────────
    from app.dashboard.extra_routes import register_extra_routes
    register_extra_routes(app)

    # ── PREMIUM FEATURES API ────────────────────────────────────────────────

    @app.route("/api/premium/status")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def premium_status():
        """
        Returns the current state of all 5 premium engine features.
        Useful for monitoring and debugging premium signal generation.
        """
        premium = _dashboard_state.get("premium", {})
        return jsonify({
            "premium_features_active": True,
            "features": {
                "f1_momentum_confluence": premium.get("momentum_confluence", {}),
                "f2_orderflow": premium.get("orderflow", {}),
                "f3_frequency_mode": premium.get("frequency_mode", {}),
                "f4_vol_surface_arb": premium.get("vol_surface_arb", {}),
                "f5_calibration": premium.get("calibration", {}),
            },
            "summary": {
                "mode": premium.get("frequency_mode", {}).get("mode", "UNKNOWN"),
                "session": premium.get("frequency_mode", {}).get("session", "UNKNOWN"),
                "opportunity_score": premium.get("frequency_mode", {}).get("opportunity", 0.0),
                "momentum_direction": premium.get("momentum_confluence", {}).get("direction", "UNKNOWN"),
                "orderflow_direction": premium.get("orderflow", {}).get("direction", "UNKNOWN"),
                "aggressive_entry_ready": premium.get("orderflow", {}).get("aggressive_entry", False),
                "vol_arb_signals": premium.get("vol_surface_arb", {}).get("arb_count", 0),
                "calibration_avg_winrate": premium.get("calibration", {}).get("avg_win_rate", 0.0),
                "calibration_total_tracked": premium.get("calibration", {}).get("total_signals_tracked", 0),
            }
        })

    @app.route("/api/premium/calibration")
    @_require_api_key
    @rate_limit(limit=20, window=60)
    def premium_calibration():
        """Detailed calibration pattern stats: top/worst performing patterns."""
        from app.engine.premium_f5_confidence_calibrator import get_calibrator
        cal = get_calibrator()
        summary = cal.get_summary()
        top = cal.get_top_patterns(10)
        worst = cal.get_worst_patterns(10)
        return jsonify({
            "summary": summary,
            "top_patterns": [{"key": k, "win_rate": round(wr, 4)} for k, wr in top],
            "worst_patterns": [{"key": k, "win_rate": round(wr, 4)} for k, wr in worst],
        })

    @app.route("/api/premium/vol_arb")
    @_require_api_key
    @rate_limit(limit=20, window=60)
    def premium_vol_arb():
        """Latest volatility surface arbitrage scan results."""
        premium = _dashboard_state.get("premium", {})
        arb_data = premium.get("vol_surface_arb", {})
        return jsonify({
            "vol_surface_arb": arb_data,
            "term_structure_shape": arb_data.get("term_shape", "UNKNOWN"),
            "25d_risk_reversal": arb_data.get("rr_25d"),
            "mispriced_contracts": arb_data.get("arb_count", 0),
            "premium_candidates": arb_data.get("premium_candidates", 0),
            "overall_arb_score": arb_data.get("overall_score", 0.0),
        })

    @app.route("/api/premium/orderflow")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def premium_orderflow():
        """Latest order flow analysis: GEX, PCVR, delta pressure."""
        premium = _dashboard_state.get("premium", {})
        return jsonify({"orderflow": premium.get("orderflow", {})})

    @app.route("/api/premium/momentum")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def premium_momentum():
        """Latest multi-timeframe momentum confluence result."""
        premium = _dashboard_state.get("premium", {})
        return jsonify({"momentum_confluence": premium.get("momentum_confluence", {})})

    # ── Feature 16: Signal Heatmap Calendar ───────────────────────────────

    @app.route("/api/analytics/heatmap")
    @_require_api_key
    @rate_limit(limit=20, window=60)
    def analytics_heatmap():
        """
        30-day rolling calendar heatmap.
        Returns per-day signal counts, grade breakdown, win/loss,
        PnL, and a 0-1 intensity value for CSS heat coloring.
        """
        days    = min(int(request.args.get("days", 30)), 90)
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_heatmap.calendar(signals, days=days))

    @app.route("/api/analytics/heatmap/week")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def analytics_heatmap_week():
        """Signal frequency by UTC hour over the past 7 days."""
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_heatmap.week_by_hour(signals))

    # ── Feature 17: PnL Attribution Breakdown ────────────────────────────

    @app.route("/api/analytics/pnl_attribution")
    @_require_api_key
    @rate_limit(limit=20, window=60)
    def analytics_pnl_attribution():
        """
        Multi-dimensional P&L attribution bundle.
        Breaks down win rate, total PnL, and profit factor by:
          strategy, grade, bias, regime, DTE bucket.
        Also includes a summary with best/worst performers.
        """
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_attribution.full_attribution(signals))

    # ── Feature 18: Quick Backtester ─────────────────────────────────────

    @app.route("/api/backtest/presets")
    @_require_api_key
    def backtest_presets():
        """Return the list of built-in backtest filter presets."""
        return jsonify({"presets": _backtester.get_presets()})

    @app.route("/api/backtest", methods=["POST"])
    @_require_api_key
    @rate_limit(limit=10, window=60)
    def run_backtest():
        """
        Run a quick in-memory backtest over recorded signal history.

        Request body (all fields optional):
            grade_filter      list[str]   e.g. ["A+", "A"]
            bias_filter       list[str]   e.g. ["BULLISH"]
            regime_filter     list[str]   e.g. ["HIGH_VOL"]
            dvol_rank_min     float       0-100
            dvol_rank_max     float       0-100
            score_min         float       0-100
            strategy_filter   list[str]
            max_loss_streak   int         circuit-breaker after N consecutive losses

        Returns trades, win_rate, total_pnl, max_drawdown, sharpe,
                profit_factor, equity_curve[], filter_summary.
        """
        filters = request.get_json(silent=True) or {}
        signals = _dashboard_state.get("recent_signals", [])
        result  = _backtester.run(signals=signals, filters=filters)
        return jsonify(result)

    # ── Feature 19: Instrument Watchlist ─────────────────────────────────

    @app.route("/api/watchlist")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def watchlist_list():
        """List all watchlist items with their current state."""
        return jsonify({
            "items": _watchlist.list_items(),
            "stats": _watchlist.stats(),
        })

    @app.route("/api/watchlist", methods=["POST"])
    @_require_api_key
    @rate_limit(limit=20, window=60)
    def watchlist_add():
        """
        Add a new watch item.

        Request body:
            label          str   (required) human name
            instrument     str   optional partial instrument name filter
            grade_min      str   "A+" | "A" | "B"  (default "B")
            score_min      float 0-100
            dvol_rank_min  float 0-100
            bias           str   "BULLISH" | "BEARISH" | null
            one_shot       bool  true = fire once then disable (default true)
        """
        data = request.get_json(silent=True) or {}
        if not data.get("label"):
            return jsonify({"error": "label is required"}), 400
        try:
            item = _watchlist.add(data)
            return jsonify({"created": item}), 201
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/watchlist/<watch_id>", methods=["DELETE"])
    @_require_api_key
    def watchlist_remove(watch_id: str):
        """Remove a watchlist item by its watch_id."""
        removed = _watchlist.remove(watch_id)
        if removed:
            return jsonify({"removed": watch_id})
        return jsonify({"error": f"watch_id '{watch_id}' not found"}), 404

    @app.route("/api/watchlist/triggered")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def watchlist_triggered():
        """
        Return the rolling log of watchlist trigger events (last 200).
        Each event records which watch item fired, the matching signal,
        and when it fired.
        """
        return jsonify({"triggered": _watchlist.list_triggered()})

    # ── Feature 20: Multi-Timeframe Regime Panel ──────────────────────────

    @app.route("/api/regime/multi")
    @_require_api_key
    @rate_limit(limit=20, window=60)
    def regime_multi():
        """
        Regime classification across 4 rolling time windows:
          24h (Intraday), 48h (Short-Term), 7d (Weekly), 30d (Monthly).
        """
        return jsonify(_multi_tf.analyze(_dashboard_state))

    # ═══════════════════════════════════════════════════════════════════════
    # v5 POWER UPGRADE — New API endpoints
    # ═══════════════════════════════════════════════════════════════════════

    # ── v5 Feature A: Regime transition log ───────────────────────────────
    from app.engine.regime_tracker import get_regime_tracker as _get_rt

    @app.route("/api/regime/transitions")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def regime_transitions():
        """
        GET /api/regime/transitions?limit=50

        Returns the most recent regime transitions logged by RegimeTracker,
        newest first.  Each entry shows from/to regime, bias, mode, alignment
        delta, ETH spot, and DVOL rank at time of transition.
        """
        limit  = min(int(request.args.get("limit", 50)), 200)
        rt     = _get_rt()
        return jsonify({
            "transitions":  rt.get_transitions(limit=limit),
            "current":      rt.get_current(),
            "stats":        rt.get_summary_stats(),
            "generated_at": __import__("datetime").datetime.utcnow().isoformat() + "Z",
        })

    @app.route("/api/regime/current")
    @_require_api_key
    def regime_current():
        """GET /api/regime/current — live regime card with duration."""
        rt = _get_rt()
        return jsonify({**rt.get_current(), **{"multi_tf": _multi_tf.analyze(_dashboard_state)}})

    # ── v5 Feature B: Rolling performance windows ─────────────────────────
    from app.analytics.rolling_stats import RollingStats as _RS

    _rolling_engine = _RS()

    @app.route("/api/performance/rolling")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def performance_rolling():
        """
        GET /api/performance/rolling

        Returns 7d / 30d / all-time performance windows side-by-side.
        Each window: trades, win_rate, total_pnl, sharpe, sortino,
        max_drawdown, profit_factor, avg_hold_hours, equity_curve.
        """
        signals = _dashboard_state.get("recent_signals", [])
        return jsonify(_rolling_engine.compute(signals))

    # ── v5 Feature C: Alert stats & admin control ─────────────────────────

    @app.route("/api/alerts/stats")
    @_require_api_key
    def alerts_stats():
        """GET /api/alerts/stats — counts by rule and severity, active cooldowns."""
        return jsonify(alert_manager.get_stats())

    @app.route("/api/alerts/recent")
    @_require_api_key
    @rate_limit(limit=30, window=60)
    def alerts_recent():
        """GET /api/alerts/recent?limit=20 — newest-first alert list."""
        limit = min(int(request.args.get("limit", 20)), 100)
        return jsonify({"alerts": alert_manager.get_recent(limit=limit)})

    @app.route("/api/alerts/clear", methods=["POST"])
    @_require_api_key
    def alerts_clear():
        """POST /api/alerts/clear — wipe the in-memory alert log."""
        n = alert_manager.clear_log()
        return jsonify({"cleared": n})

    # ── v5 Feature D: Admin action log ────────────────────────────────────

    @app.route("/api/admin/action_log")
    @_require_api_key
    def admin_action_log():
        """
        GET /api/admin/action_log?limit=50

        Returns recent admin Telegram commands with user_id, command,
        detail, and timestamp.  Protected by API key.
        """
        from app.bot.handlers_admin import get_action_log
        limit = min(int(request.args.get("limit", 50)), 200)
        return jsonify({"actions": get_action_log(limit=limit)})

    # ── v5 Feature E: Trading pause state ─────────────────────────────────

    @app.route("/api/admin/trading_state")
    @_require_api_key
    def trading_state():
        """GET /api/admin/trading_state — is signal dispatch paused?"""
        from app.bot.handlers_admin import is_trading_paused
        return jsonify({
            "paused":       is_trading_paused(),
            "stress_blocked": _dashboard_state.get("stress_blocked", False),
            "event_risk":   _dashboard_state.get("event_risk_active", False),
        })

    @app.route("/api/admin/trading_state", methods=["POST"])
    @_require_api_key
    def set_trading_state():
        """
        POST /api/admin/trading_state  body: {"paused": true|false}

        Allows the web dashboard to pause/resume dispatch without Telegram.
        """
        import app.bot.handlers_admin as _adm
        body = request.get_json(silent=True) or {}
        if "paused" not in body:
            return jsonify({"error": "Field 'paused' (bool) required"}), 400
        _adm._trading_paused = bool(body["paused"])
        return jsonify({"paused": _adm._trading_paused})

    # ── v5 Feature F: Signal pattern summary ─────────────────────────────

    @app.route("/api/signals/patterns")
    @_require_api_key
    @rate_limit(limit=20, window=60)
    def signals_patterns():
        """
        GET /api/signals/patterns

        Returns a compact pattern summary: most common grade, bias, regime,
        strategy; win rate per hour-of-day bucket; and a top-5 instrument
        frequency list.  Useful for spotting structural edges.
        """
        signals = _dashboard_state.get("recent_signals", [])
        from collections import Counter

        def _wrs(sigs):
            decided = [s for s in sigs if s.get("status") in ("WIN", "LOSS")]
            if not decided:
                return 0.0
            wins = sum(1 for s in decided if s.get("status") == "WIN")
            return round(wins / len(decided), 4)

        grade_c   = Counter(s.get("grade") for s in signals)
        bias_c    = Counter(s.get("bias") for s in signals)
        regime_c  = Counter(s.get("regime") for s in signals)
        strat_c   = Counter(s.get("strategy") for s in signals)
        instr_c   = Counter(s.get("instrument_name") for s in signals)

        # Hour-of-day win-rate buckets
        hour_buckets: dict = {}
        for s in signals:
            ts = s.get("generated_at", "")
            try:
                from datetime import datetime, timezone
                dt = datetime.fromisoformat(str(ts))
                h  = dt.hour
            except Exception:
                continue
            hour_buckets.setdefault(h, []).append(s)
        hour_wr = {h: _wrs(sigs) for h, sigs in hour_buckets.items()}

        return jsonify({
            "total_signals":      len(signals),
            "most_common_grade":  grade_c.most_common(3),
            "most_common_bias":   bias_c.most_common(3),
            "most_common_regime": regime_c.most_common(3),
            "most_common_strategy": strat_c.most_common(5),
            "top_instruments":    instr_c.most_common(5),
            "win_rate_by_hour":   {str(h): wr for h, wr in sorted(hour_wr.items())},
            "overall_win_rate":   _wrs(signals),
            "generated_at":       __import__("datetime").datetime.utcnow().isoformat() + "Z",
        })

    # ── v5 Feature G: Enhanced SSE — now includes regime + alert count ────
    # (The existing /api/stream is enhanced by monkey-patching its generator
    #  — instead, we add a richer /api/stream/v2 endpoint)

    @app.route("/api/stream/v2")
    def sse_stream_v2():
        """
        SSE v2: pushes all original fields PLUS regime, recommended_mode,
        alert_count, paused flag, and rolling 7d PnL.  Compatible with the
        existing SSE client — just change the URL to /api/stream/v2.
        """
        from app.bot.handlers_admin import is_trading_paused as _itp

        def _gen():
            try:
                while True:
                    st   = _dashboard_state
                    port = st.get("portfolio", {})

                    # Rolling 7d PnL (lightweight — just total_pnl from perf)
                    perf    = st.get("performance", {}) or {}
                    pnl_7d  = perf.get("total_pnl_usd", 0.0)

                    # Regime
                    rt_current = {}
                    try:
                        rt_current = _get_rt().get_current()
                    except Exception:
                        pass

                    payload = {
                        # ── original fields ──
                        "eth_spot":      st.get("eth_spot", 0.0),
                        "dvol_rank":     st.get("dvol_rank", 0.0),
                        "dvol_current":  st.get("dvol_current", 0.0),
                        "last_scan":     str(st.get("last_scan", ""))[:19],
                        "signal_count":  len(st.get("recent_signals", [])),
                        "open_trades":   port.get("open_trades", 0),
                        "daily_premium": port.get("daily_premium", 0.0),
                        "loss_streak":   port.get("loss_streak", 0),
                        "event_risk":    st.get("event_risk_active", False),
                        # ── v5 additions ──
                        "regime":           rt_current.get("regime", st.get("regime", "—")),
                        "recommended_mode": rt_current.get("recommended_mode", "NORMAL"),
                        "regime_duration_min": rt_current.get("duration_minutes"),
                        "alert_count":      len(alert_manager.get_recent(limit=100)),
                        "paused":           _itp(),
                        "pnl_7d":           round(pnl_7d, 2),
                    }
                    yield f"data: {json.dumps(payload)}\n\n"
                    time.sleep(5)
            except GeneratorExit:
                pass

        return Response(
            stream_with_context(_gen()),
            mimetype="text/event-stream",
            headers={
                "Cache-Control":     "no-cache",
                "X-Accel-Buffering": "no",
                "Connection":        "keep-alive",
            },
        )

    # ── v5 Feature H: Backtester preset runner (GET convenience) ─────────

    @app.route("/api/backtest/run/<preset_name>")
    @_require_api_key
    @rate_limit(limit=10, window=60)
    def backtest_run_preset(preset_name: str):
        """
        GET /api/backtest/run/<preset_name>

        Runs one of the named presets from QuickBacktester.BACKTEST_PRESETS
        against the current signal cache.  Preset names (URL-encode spaces
        as %20 or use underscores):
            a_plus_only | high_conviction_bullish | conservative
        """
        from app.engine.quick_backtester import BACKTEST_PRESETS, QuickBacktester
        name    = preset_name.replace("_", " ").lower()
        preset  = next(
            (p for p in BACKTEST_PRESETS if p["name"].lower() == name), None
        )
        if not preset:
            names = [p["name"] for p in BACKTEST_PRESETS]
            return jsonify({"error": f"Preset not found. Available: {names}"}), 404
        signals = _dashboard_state.get("recent_signals", [])
        result  = QuickBacktester().run(signals=signals, filters=preset["filters"])
        result["preset_name"]        = preset["name"]
        result["preset_description"] = preset["description"]
        return jsonify(result)

    # ── v5 Feature I: Comprehensive system summary for monitoring ─────────

    @app.route("/api/system/summary")
    @_require_api_key
    def system_summary():
        """
        GET /api/system/summary

        Single endpoint that aggregates: health, portfolio, performance,
        regime, alert stats, rate-limit stats, and trading state.
        Designed for external monitoring dashboards (Grafana, etc.).
        """
        import psutil, os, time as _time
        from app.bot.handlers_admin import is_trading_paused as _itp

        proc   = psutil.Process(os.getpid())
        mem    = proc.memory_info()
        uptime = _time.time() - _start_time

        port   = _dashboard_state.get("portfolio", {})
        perf   = _dashboard_state.get("performance", {}) or {}
        rt     = _get_rt().get_current()
        a_stats= alert_manager.get_stats()

        return jsonify({
            "system": {
                "uptime_seconds":    round(uptime, 1),
                "memory_rss_mb":     round(mem.rss / 1_048_576, 1),
                "cpu_percent":       proc.cpu_percent(interval=0.05),
                "paused":            _itp(),
            },
            "market": {
                "eth_spot":      _dashboard_state.get("eth_spot", 0.0),
                "dvol_rank":     _dashboard_state.get("dvol_rank", 0.0),
                "dvol_current":  _dashboard_state.get("dvol_current", 0.0),
                "event_risk":    _dashboard_state.get("event_risk_active", False),
            },
            "portfolio": {
                "open_trades":   port.get("open_trades", 0),
                "daily_premium": port.get("daily_premium", 0.0),
                "loss_streak":   port.get("loss_streak", 0),
            },
            "performance": {
                "win_rate":      perf.get("win_rate", 0.0),
                "total_pnl":     perf.get("total_pnl_usd", 0.0),
                "profit_factor": perf.get("profit_factor", 0.0),
            },
            "regime": {
                "current":           rt.get("regime", "UNKNOWN"),
                "recommended_mode":  rt.get("recommended_mode", "NORMAL"),
                "duration_minutes":  rt.get("duration_minutes"),
            },
            "alerts": a_stats,
            "signals": {
                "total_cached":   len(_dashboard_state.get("recent_signals", [])),
                "last_scan":      str(_dashboard_state.get("last_scan", ""))[:19],
            },
            "generated_at": __import__("datetime").datetime.utcnow().isoformat() + "Z",
        })


# ── HTML template ──────────────────────────────────────────────────────────

def _build_html() -> str:  # noqa: C901
    state    = _dashboard_state
    signals  = state.get("recent_signals", [])
    perf     = state.get("performance", {})
    portfolio = state.get("portfolio", {})
    eth_spot = state.get("eth_spot", 0.0)
    dvol     = state.get("dvol_rank", 0.0)
    dvol_cur = state.get("dvol_current", 0.0)
    last_scan = state.get("last_scan", "—")
    event_risk   = state.get("event_risk_active", False)
    event_reason = state.get("event_risk_reason", "")

    win_rate     = perf.get("win_rate", 0) * 100
    total_pnl    = perf.get("total_pnl_usd", 0.0)
    total_trades = perf.get("total_trades", 0)
    wins         = perf.get("wins", 0)
    losses       = perf.get("losses", 0)
    expectancy   = perf.get("expectancy_usd", 0.0)
    pf           = perf.get("profit_factor", 0.0)

    open_trades    = portfolio.get("open_trades", 0)
    open_calls     = portfolio.get("open_calls", 0)
    open_puts      = portfolio.get("open_puts", 0)
    daily_prem     = portfolio.get("daily_premium", 0.0)
    loss_streak    = portfolio.get("loss_streak", 0)
    stress_blocked = portfolio.get("stress_blocked", False)
    stress_reason  = portfolio.get("stress_reason", "")

    # Build signal table rows
    rows_html = ""
    for s in signals[:12]:
        grade   = s.get("grade", "—")
        score   = s.get("score", 0)
        inst    = s.get("instrument_name", "—")
        strat   = s.get("strategy", "—").replace("_", " ").title()
        status  = s.get("status", "—")
        gen     = str(s.get("generated_at", ""))[:19]
        sig_id  = s.get("signal_id", "")
        g_cls   = {"A+": "grade-aplus", "A": "grade-a", "B": "grade-b"}.get(grade, "grade-fail")
        s_cls   = ("status-active"  if status == "ACTIVE" else
                   "status-pending" if "PENDING" in status else "status-closed")
        rows_html += f"""
        <tr class="signal-row" data-sid="{sig_id}" title="Click for full details">
          <td><span class="badge {g_cls}">{grade}</span></td>
          <td><span class="score-val">{score:.1f}</span></td>
          <td><code class="instrument">{inst}</code></td>
          <td>{strat}</td>
          <td><span class="status-pill {s_cls}">{status}</span></td>
          <td class="ts">{gen}</td>
        </tr>"""

    if not rows_html:
        rows_html = '<tr><td colspan="6" class="empty-row">No signals generated yet</td></tr>'

    block_banner = ""
    if stress_blocked:
        block_banner = f'<div class="alert-banner">⚡ STRESS BLOCK: {stress_reason}</div>'
    elif event_risk:
        block_banner = f'<div class="alert-banner alert-yellow">⚠ EVENT RISK: {event_reason}</div>'

    pnl_cls = "pos" if total_pnl >= 0 else "neg"
    wr_cls  = "pos" if win_rate >= 50 else "neg"
    exp_cls = "pos" if expectancy >= 0 else "neg"

    # Chart.js data (Feature 3)
    pnl_history  = state.get("pnl_history", [])
    chart_labels = json.dumps([p["ts"][:10] for p in pnl_history])
    chart_data   = json.dumps([round(p["cumulative_pnl"], 2) for p in pnl_history])
    chart_empty  = "" if pnl_history else '<div class="chart-empty">Equity curve builds as trades close</div>'

    # Feature 7 auth badge
    auth_badge = ('<span class="auth-badge">🔐 AUTH ON</span>'
                  if os.environ.get("API_KEY") else "")

    loss_card_cls = "danger" if loss_streak >= 2 else ""
    loss_val_cls  = "neg"    if loss_streak >= 2 else ""
    pf_cls        = "pos"    if pf >= 1.5 else ""
    last_scan_str = str(last_scan)[:19] if last_scan else "—"

    return f"""<!DOCTYPE html>
<html lang="en" data-theme="dark">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width,initial-scale=1">
  <title>ETH Signal Bot</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link href="https://fonts.googleapis.com/css2?family=Syne:wght@400;600;700;800&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
  <script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
  <style>
    :root {{
      --bg:      #060810; --surface: #0d1117; --surface2: #161b27;
      --border:  #1e2535; --border2: #2a3349;
      --text:    #dde3f0; --muted:   #5b6888;
      --accent:  #4af0c8; --accent2: #3b82f6;
      --danger:  #f43f5e; --warn:    #f59e0b;
      --pos:     #34d399; --neg:     #f43f5e;
      --aplus:   #4af0c8; --a:       #3b82f6; --b: #f59e0b;
      --radius:  6px;
      --mono:    'JetBrains Mono', monospace;
      --sans:    'Syne', sans-serif;
    }}
    /* Feature 8: light mode */
    [data-theme="light"] {{
      --bg: #f0f2f8; --surface: #ffffff; --surface2: #e8ecf5;
      --border: #d1d9eb; --border2: #b8c4da;
      --text: #1a2040; --muted: #6b7a9e;
    }}
    *, *::before, *::after {{ box-sizing:border-box; margin:0; padding:0; }}
    body {{
      background:var(--bg); color:var(--text);
      font-family:var(--sans); font-size:14px;
      min-height:100vh; overflow-x:hidden;
      transition:background 0.25s, color 0.25s;
    }}
    body::before {{
      content:''; position:fixed; inset:0; z-index:0;
      background-image:
        linear-gradient(var(--border) 1px, transparent 1px),
        linear-gradient(90deg, var(--border) 1px, transparent 1px);
      background-size:40px 40px; opacity:0.35; pointer-events:none;
    }}
    .wrap {{ position:relative; z-index:1; max-width:1280px; margin:0 auto; padding:28px 24px 60px; }}
    /* header */
    header {{
      display:flex; align-items:center; justify-content:space-between;
      margin-bottom:32px; padding-bottom:20px;
      border-bottom:1px solid var(--border);
      flex-wrap:wrap; gap:12px;
    }}
    .logo {{ display:flex; align-items:center; gap:12px; }}
    .logo-mark {{
      width:36px; height:36px; background:var(--accent);
      border-radius:8px; display:flex; align-items:center; justify-content:center;
      font-size:18px; box-shadow:0 0 20px rgba(74,240,200,0.35); flex-shrink:0;
    }}
    .logo-text {{ font-size:18px; font-weight:800; letter-spacing:-0.02em; }}
    .logo-text span {{ color:var(--accent); }}
    .header-right {{ display:flex; align-items:center; gap:12px; flex-wrap:wrap; }}
    .live-dot {{
      display:flex; align-items:center; gap:6px;
      font-size:12px; color:var(--muted); font-family:var(--mono);
    }}
    .live-dot::before {{
      content:''; width:7px; height:7px; border-radius:50%;
      background:var(--accent); box-shadow:0 0 8px var(--accent);
      animation:pulse 2s ease infinite;
    }}
    @keyframes pulse {{ 0%,100%{{opacity:1}} 50%{{opacity:0.3}} }}
    .last-scan {{ font-family:var(--mono); font-size:11px; color:var(--muted); }}
    /* Feature 8 toggle */
    .theme-btn {{
      background:var(--surface); border:1px solid var(--border2);
      color:var(--text); border-radius:var(--radius);
      padding:5px 11px; font-size:13px; cursor:pointer;
      font-family:var(--mono); transition:border-color 0.2s;
    }}
    .theme-btn:hover {{ border-color:var(--accent); }}
    .auth-badge {{
      font-size:10px; font-family:var(--mono);
      background:rgba(74,240,200,0.08);
      border:1px solid rgba(74,240,200,0.25);
      color:var(--accent); border-radius:4px; padding:2px 7px;
    }}
    /* alerts */
    .alert-banner {{
      background:rgba(244,63,94,0.12); border:1px solid rgba(244,63,94,0.4);
      color:#fca5a5; padding:10px 16px; border-radius:var(--radius);
      margin-bottom:24px; font-size:13px; font-family:var(--mono);
    }}
    .alert-yellow {{ background:rgba(245,158,11,0.10); border-color:rgba(245,158,11,0.35); color:#fcd34d; }}
    /* cards */
    .cards {{
      display:grid; grid-template-columns:repeat(auto-fill, minmax(160px,1fr));
      gap:12px; margin-bottom:32px;
    }}
    .card {{
      background:var(--surface); border:1px solid var(--border);
      border-radius:var(--radius); padding:16px;
      position:relative; overflow:hidden; transition:border-color 0.2s, background 0.25s;
    }}
    .card:hover {{ border-color:var(--border2); }}
    .card::after {{
      content:''; position:absolute; top:0; left:0; right:0;
      height:2px; background:var(--accent); opacity:0.5;
    }}
    .card.accent2::after {{ background:var(--accent2); }}
    .card.warn::after    {{ background:var(--warn); }}
    .card.danger::after  {{ background:var(--danger); }}
    .card-label {{ font-size:10px; font-weight:600; letter-spacing:0.08em; text-transform:uppercase; color:var(--muted); margin-bottom:10px; }}
    .card-val   {{ font-size:26px; font-weight:800; letter-spacing:-0.03em; line-height:1; color:var(--text); transition:color 0.3s; }}
    .card-val.pos    {{ color:var(--pos); }}
    .card-val.neg    {{ color:var(--neg); }}
    .card-val.accent {{ color:var(--accent); }}
    .card-sub {{ font-size:11px; color:var(--muted); margin-top:6px; font-family:var(--mono); }}
    /* section */
    .section-head {{ display:flex; align-items:center; gap:10px; margin-bottom:14px; }}
    .section-title {{ font-size:13px; font-weight:700; letter-spacing:0.06em; text-transform:uppercase; color:var(--muted); white-space:nowrap; }}
    .section-line {{ flex:1; height:1px; background:var(--border); }}
    .section-actions {{ display:flex; gap:8px; }}
    /* Feature 4 export buttons */
    .export-btn {{
      background:var(--surface); border:1px solid var(--border2);
      color:var(--muted); border-radius:var(--radius);
      padding:4px 10px; font-size:11px; font-family:var(--mono);
      cursor:pointer; text-decoration:none;
      display:inline-flex; align-items:center; gap:4px;
      transition:border-color 0.2s, color 0.2s;
    }}
    .export-btn:hover {{ border-color:var(--accent); color:var(--accent); }}
    /* perf grid */
    .perf-grid {{
      display:grid; grid-template-columns:repeat(auto-fill, minmax(140px,1fr));
      gap:10px; margin-bottom:32px;
    }}
    .perf-card {{
      background:var(--surface); border:1px solid var(--border);
      border-radius:var(--radius); padding:12px 14px; transition:background 0.25s;
    /* ── PREMIUM ENGINE PANEL ── */
    .premium-grid {{
      display:grid; grid-template-columns:repeat(auto-fill, minmax(180px,1fr));
      gap:12px; margin-bottom:32px;
    }}
    .premium-card {{
      background:var(--surface); border:1px solid var(--border);
      border-radius:var(--radius); padding:14px 16px;
      position:relative; overflow:hidden; transition:border-color 0.2s;
    }}
    .premium-card::after {{
      content:''; position:absolute; top:0; left:0; right:0;
      height:2px;
      background:linear-gradient(90deg, var(--accent) 0%, var(--accent2) 100%);
    }}
    .premium-card:hover {{ border-color:var(--accent); }}
    .premium-badge {{
      display:inline-block; font-size:9px; font-weight:800;
      letter-spacing:0.1em; color:var(--bg);
      background:linear-gradient(90deg,var(--accent),var(--accent2));
      border-radius:3px; padding:1px 6px; margin-bottom:8px;
    }}
    .premium-label {{ font-size:10px; font-weight:600; letter-spacing:0.07em; text-transform:uppercase; color:var(--muted); margin-bottom:6px; }}
    .premium-val {{ font-size:18px; font-weight:800; color:var(--text); letter-spacing:-0.02em; line-height:1.1; margin-bottom:4px; }}
    .premium-val.bullish {{ color:var(--pos); }}
    .premium-val.bearish {{ color:var(--neg); }}
    .premium-val.aggressive {{ color:#f59e0b; }}
    .premium-val.conservative {{ color:var(--muted); }}
    .premium-sub {{ font-size:10px; color:var(--muted); font-family:var(--mono); }}
    }}
    .perf-label {{ font-size:10px; font-weight:600; letter-spacing:0.07em; text-transform:uppercase; color:var(--muted); margin-bottom:6px; }}
    .perf-val   {{ font-size:18px; font-weight:700; letter-spacing:-0.02em; color:var(--text); }}
    .perf-val.pos {{ color:var(--pos); }}
    .perf-val.neg {{ color:var(--neg); }}
    /* Feature 3 equity chart */
    .chart-wrap {{
      background:var(--surface); border:1px solid var(--border);
      border-radius:var(--radius); padding:20px;
      margin-bottom:32px; height:200px; position:relative;
    }}
    .chart-empty {{
      position:absolute; inset:0; display:flex; align-items:center;
      justify-content:center; color:var(--muted);
      font-family:var(--mono); font-size:12px;
    }}
    /* signals table */
    .table-wrap {{
      background:var(--surface); border:1px solid var(--border);
      border-radius:var(--radius); overflow:hidden;
    }}
    table {{ width:100%; border-collapse:collapse; }}
    thead tr {{ background:var(--surface2); border-bottom:1px solid var(--border); }}
    th {{ padding:10px 14px; text-align:left; font-size:10px; font-weight:600; letter-spacing:0.08em; text-transform:uppercase; color:var(--muted); }}
    tbody tr {{ border-bottom:1px solid var(--border); transition:background 0.12s; }}
    tbody tr:last-child {{ border-bottom:none; }}
    .signal-row {{ cursor:pointer; }}
    .signal-row:hover {{ background:var(--surface2); }}
    td {{ padding:11px 14px; font-size:13px; vertical-align:middle; }}
    .badge {{ display:inline-block; padding:2px 9px; border-radius:100px; font-size:11px; font-weight:700; font-family:var(--mono); letter-spacing:0.02em; }}
    .grade-aplus {{ background:rgba(74,240,200,0.12); color:var(--aplus); border:1px solid rgba(74,240,200,0.3); }}
    .grade-a     {{ background:rgba(59,130,246,0.12); color:var(--a);     border:1px solid rgba(59,130,246,0.3); }}
    .grade-b     {{ background:rgba(245,158,11,0.12); color:var(--b);     border:1px solid rgba(245,158,11,0.3); }}
    .grade-fail  {{ background:rgba(244,63,94,0.08);  color:var(--danger);border:1px solid rgba(244,63,94,0.2);  }}
    .score-val   {{ font-family:var(--mono); font-size:13px; font-weight:500; }}
    code.instrument {{
      font-family:var(--mono); font-size:12px;
      background:var(--surface2); border:1px solid var(--border);
      padding:2px 7px; border-radius:4px; color:#a5b4fc;
    }}
    .status-pill {{ display:inline-block; padding:2px 8px; border-radius:100px; font-size:10px; font-weight:700; letter-spacing:0.05em; text-transform:uppercase; font-family:var(--mono); }}
    .status-active  {{ background:rgba(52,211,153,0.1); color:var(--pos);  }}
    .status-pending {{ background:rgba(245,158,11,0.1); color:var(--warn); }}
    .status-closed  {{ background:rgba(91,104,136,0.15);color:var(--muted);}}
    .ts {{ font-family:var(--mono); font-size:11px; color:var(--muted); }}
    .empty-row {{ text-align:center; color:var(--muted); font-family:var(--mono); font-size:12px; padding:28px !important; }}
    /* Feature 2: signal modal */
    .modal-overlay {{
      display:none; position:fixed; inset:0; z-index:1000;
      background:rgba(6,8,16,0.85); backdrop-filter:blur(4px);
      align-items:center; justify-content:center; padding:20px;
    }}
    .modal-overlay.open {{ display:flex; }}
    .modal {{
      background:var(--surface); border:1px solid var(--border2);
      border-radius:10px; padding:28px;
      max-width:540px; width:100%; max-height:80vh; overflow-y:auto;
      position:relative;
    }}
    .modal-close {{
      position:absolute; top:14px; right:16px;
      background:none; border:none; color:var(--muted);
      font-size:20px; cursor:pointer; line-height:1;
    }}
    .modal-close:hover {{ color:var(--text); }}
    .modal-title {{ font-size:15px; font-weight:700; margin-bottom:18px; display:flex; align-items:center; gap:10px; }}
    .modal-grid {{ display:grid; grid-template-columns:1fr 1fr; gap:10px; }}
    .modal-field {{ background:var(--surface2); border:1px solid var(--border); border-radius:var(--radius); padding:10px 12px; }}
    .modal-field-label {{ font-size:9px; font-weight:700; letter-spacing:0.08em; text-transform:uppercase; color:var(--muted); margin-bottom:4px; }}
    .modal-field-val   {{ font-family:var(--mono); font-size:13px; color:var(--text); }}
    .modal-loading {{ text-align:center; padding:30px; color:var(--muted); font-family:var(--mono); font-size:12px; }}
    /* footer */
    footer {{
      margin-top:40px; padding-top:16px; border-top:1px solid var(--border);
      display:flex; justify-content:space-between; align-items:center;
      font-size:11px; color:var(--muted); font-family:var(--mono);
      flex-wrap:wrap; gap:8px;
    }}

    /* ── F16-F20 shared helpers ─────────────────────────────────────── */
    .feat-badge {{
      font-size:10px; font-family:var(--mono);
      background:var(--accent2); color:#fff;
      border-radius:3px; padding:1px 5px; margin-left:6px;
      vertical-align:middle; letter-spacing:.05em;
    }}
    .heatmap-loading, .attr-loading {{
      color:var(--muted); font-size:13px; padding:16px 0;
    }}

    /* ── Feature 16: Heatmap ─────────────────────────────────────────── */
    .heatmap-wrap {{
      display:flex; flex-wrap:wrap; gap:4px;
      margin-top:12px;
    }}
    .hm-day {{
      width:28px; height:28px; border-radius:3px;
      background:color-mix(in srgb, var(--accent2) calc(var(--i)*100%), var(--surface2));
      border:1px solid var(--border);
      cursor:default; position:relative;
      transition:transform .1s;
    }}
    .hm-day:hover {{ transform:scale(1.25); z-index:10; }}
    .hm-day[title]:hover::after {{
      content:attr(title);
      position:absolute; bottom:34px; left:50%; transform:translateX(-50%);
      background:var(--surface2); border:1px solid var(--border2);
      color:var(--text); font-size:11px; font-family:var(--mono);
      padding:4px 8px; border-radius:4px; white-space:nowrap; z-index:20;
    }}
    .hm-swatch {{
      display:inline-block; width:14px; height:14px; border-radius:2px;
      background:color-mix(in srgb, var(--accent2) calc(var(--i)*100%), var(--surface2));
      vertical-align:middle; margin:0 2px;
    }}
    .heatmap-legend {{
      font-size:11px; color:var(--muted); margin-top:6px;
      display:flex; align-items:center; gap:4px;
    }}

    /* ── Feature 17: Attribution ─────────────────────────────────────── */
    .attr-grid {{
      display:grid;
      grid-template-columns:repeat(auto-fit,minmax(260px,1fr));
      gap:14px; margin-top:12px;
    }}
    .attr-card {{
      background:var(--surface2); border:1px solid var(--border);
      border-radius:var(--radius); padding:12px 14px;
    }}
    .attr-title {{ font-size:11px; color:var(--muted); text-transform:uppercase;
                   letter-spacing:.08em; margin-bottom:8px; }}
    .attr-row {{
      display:flex; justify-content:space-between; align-items:center;
      padding:4px 0; border-bottom:1px solid var(--border); font-size:12px;
    }}
    .attr-row:last-child {{ border-bottom:none; }}
    .attr-label {{ color:var(--text); font-family:var(--mono); }}
    .attr-val   {{ color:var(--muted); font-family:var(--mono); font-size:11px; }}
    .attr-pos   {{ color:var(--pos) !important; }}
    .attr-neg   {{ color:var(--neg) !important; }}

    /* ── Feature 18: Backtester ──────────────────────────────────────── */
    .bt-wrap {{
      display:grid; grid-template-columns:300px 1fr;
      gap:16px; margin-top:12px;
    }}
    @media(max-width:700px){{ .bt-wrap {{ grid-template-columns:1fr; }} }}
    .bt-controls {{
      background:var(--surface2); border:1px solid var(--border);
      border-radius:var(--radius); padding:14px;
    }}
    .bt-row {{
      display:flex; flex-direction:column; gap:4px; margin-bottom:10px;
    }}
    .bt-row > label {{
      font-size:11px; color:var(--muted); text-transform:uppercase; letter-spacing:.06em;
    }}
    .bt-checks {{ display:flex; gap:10px; flex-wrap:wrap; }}
    .bt-checks label {{ font-size:12px; color:var(--text); display:flex; gap:4px; align-items:center; cursor:pointer; }}
    .bt-input {{
      background:var(--surface); border:1px solid var(--border2);
      color:var(--text); border-radius:4px; padding:5px 8px;
      font-family:var(--mono); font-size:12px; width:100%;
    }}
    .bt-actions {{ display:flex; gap:8px; margin-top:4px; }}
    .bt-btn {{
      background:var(--accent2); color:#fff; border:none; border-radius:4px;
      padding:7px 14px; font-size:12px; cursor:pointer; font-family:var(--sans);
      font-weight:600; transition:opacity .15s;
    }}
    .bt-btn:hover {{ opacity:.85; }}
    .bt-btn-sec {{ background:var(--surface); border:1px solid var(--border2); color:var(--muted); }}
    .bt-results {{
      background:var(--surface2); border:1px solid var(--border);
      border-radius:var(--radius); padding:14px;
    }}
    .bt-placeholder {{ color:var(--muted); font-size:13px; padding:20px 0; text-align:center; }}
    .bt-stats-grid {{
      display:grid; grid-template-columns:repeat(auto-fit,minmax(130px,1fr)); gap:10px;
    }}
    .bt-stat {{
      background:var(--surface); border:1px solid var(--border);
      border-radius:4px; padding:10px 12px;
    }}
    .bt-stat-label {{ font-size:10px; color:var(--muted); text-transform:uppercase; letter-spacing:.06em; }}
    .bt-stat-val   {{ font-size:18px; font-weight:700; font-family:var(--mono); margin-top:2px; }}
    .bt-presets-panel {{
      background:var(--surface2); border:1px solid var(--border);
      border-radius:var(--radius); padding:12px; margin-top:8px;
      display:flex; flex-wrap:wrap; gap:8px;
    }}
    .bt-preset-btn {{
      background:var(--surface); border:1px solid var(--border2); color:var(--text);
      border-radius:4px; padding:6px 12px; font-size:12px; cursor:pointer;
    }}
    .bt-preset-btn:hover {{ border-color:var(--accent2); color:var(--accent2); }}

    /* ── Feature 19: Watchlist ───────────────────────────────────────── */
    .wl-form {{
      background:var(--surface2); border:1px solid var(--border);
      border-radius:var(--radius); padding:14px;
      display:flex; flex-wrap:wrap; gap:8px; margin-top:10px;
      align-items:flex-end;
    }}
    .wl-input {{
      background:var(--surface); border:1px solid var(--border2);
      color:var(--text); border-radius:4px; padding:6px 10px;
      font-size:12px; font-family:var(--mono); flex:1; min-width:130px;
    }}
    .wl-check {{ font-size:12px; color:var(--muted); display:flex; gap:6px; align-items:center; }}
    .wl-list {{ margin-top:10px; display:flex; flex-direction:column; gap:6px; }}
    .wl-item {{
      background:var(--surface2); border:1px solid var(--border);
      border-radius:var(--radius); padding:10px 14px;
      display:flex; align-items:center; gap:12px; font-size:12px;
    }}
    .wl-item-label {{ font-weight:600; color:var(--text); flex:1; }}
    .wl-item-conds {{ color:var(--muted); font-family:var(--mono); font-size:11px; flex:2; }}
    .wl-item-count {{ color:var(--accent); font-family:var(--mono); min-width:60px; }}
    .wl-item-del {{
      background:none; border:1px solid var(--border2); color:var(--neg);
      border-radius:4px; padding:3px 8px; cursor:pointer; font-size:11px;
    }}
    .wl-item-del:hover {{ background:var(--neg); color:#fff; }}
    .wl-disabled {{ opacity:.45; }}
    .wl-empty {{ color:var(--muted); font-size:13px; padding:12px 0; }}

    /* ── Feature 20: Multi-TF Regime ─────────────────────────────────── */
    .mtf-grid {{
      display:grid;
      grid-template-columns:repeat(auto-fit,minmax(200px,1fr));
      gap:12px; margin-top:12px;
    }}
    .mtf-card {{
      background:var(--surface2); border:1px solid var(--border);
      border-radius:var(--radius); padding:14px;
    }}
    .mtf-window  {{ font-size:10px; color:var(--muted); text-transform:uppercase; letter-spacing:.08em; }}
    .mtf-label   {{ font-size:12px; color:var(--text); margin:2px 0 6px; }}
    .mtf-regime  {{ font-size:20px; font-weight:700; font-family:var(--mono); margin-bottom:4px; }}
    .mtf-regime.EXTREME_VOL {{ color:#f43f5e; }}
    .mtf-regime.HIGH_VOL    {{ color:#f59e0b; }}
    .mtf-regime.NORMAL      {{ color:#34d399; }}
    .mtf-regime.LOW_VOL     {{ color:#5b6888; }}
    .mtf-meta  {{ font-size:11px; color:var(--muted); font-family:var(--mono); line-height:1.6; }}
    .mtf-align {{ font-size:10px; border-radius:3px; padding:1px 5px;
                  font-family:var(--mono); margin-top:6px; display:inline-block; }}
    .mtf-align.ALIGNED   {{ background:rgba(52,211,153,.15); color:#34d399; }}
    .mtf-align.CONFLICTED{{ background:rgba(244,63,94,.15);  color:#f43f5e; }}
    .mtf-align.MIXED     {{ background:rgba(245,158,11,.15); color:#f59e0b; }}
    .mtf-summary {{
      margin-top:12px; background:var(--surface2); border:1px solid var(--border);
      border-radius:var(--radius); padding:12px 16px;
      display:flex; gap:24px; flex-wrap:wrap; font-size:13px;
    }}
    .mtf-sum-item {{ display:flex; flex-direction:column; gap:2px; }}
    .mtf-sum-label {{ font-size:10px; color:var(--muted); text-transform:uppercase; letter-spacing:.06em; }}
    .mtf-sum-val   {{ font-weight:600; font-family:var(--mono); }}
    .mode-AGGRESSIVE {{ color:#34d399; }}
    .mode-NORMAL     {{ color:#3b82f6; }}
    .mode-CONSERVATIVE{{ color:#f59e0b; }}
    .mode-PAUSE      {{ color:#f43f5e; }}
  </style>
</head>
<body>
<div class="wrap">

  <header>
    <div class="logo">
      <div class="logo-mark">⚡</div>
      <div class="logo-text">ETH <span>Signal</span> Bot</div>
    </div>
    <div class="header-right">
      <div class="live-dot" id="live-indicator">LIVE</div>
      <div class="last-scan" id="last-scan-ts">Last scan: {last_scan_str}</div>
      {auth_badge}
      <a href="/trades"   style="padding:5px 10px;background:rgba(74,240,200,.08);border:1px solid rgba(74,240,200,.2);border-radius:6px;color:#4af0c8;font-size:12px;font-weight:600;text-decoration:none;">📋 Trades</a>
      <a href="/events"   style="padding:5px 10px;background:rgba(245,158,11,.08);border:1px solid rgba(245,158,11,.2);border-radius:6px;color:#f59e0b;font-size:12px;font-weight:600;text-decoration:none;">📅 Events</a>
      <a href="/settings" style="padding:5px 10px;background:rgba(255,255,255,.04);border:1px solid #1e2535;border-radius:6px;color:#5b6888;font-size:12px;font-weight:600;text-decoration:none;">⚙ Settings</a>
      <a href="/logs"     style="padding:5px 10px;background:rgba(255,255,255,.04);border:1px solid #1e2535;border-radius:6px;color:#5b6888;font-size:12px;font-weight:600;text-decoration:none;">🗒 Logs</a>
      <a href="/ai" style="padding:5px 10px;background:rgba(99,102,241,.15);border:1px solid rgba(99,102,241,.3);border-radius:6px;color:#818cf8;font-size:12px;font-weight:600;text-decoration:none;" id="ai-nav-link">🤖 AI</a>
      <button class="theme-btn" id="theme-toggle" onclick="toggleTheme()">☀ Light</button>
    </div>
  </header>

  {block_banner}

  <!-- Live Market + Portfolio Cards -->
  <div class="cards">
    <div class="card">
      <div class="card-label">ETH Spot</div>
      <div class="card-val accent" id="live-eth-spot">${eth_spot:,.0f}</div>
      <div class="card-sub">USD</div>
    </div>
    <div class="card">
      <div class="card-label">DVOL Current</div>
      <div class="card-val" id="live-dvol-cur">{dvol_cur:.1f}</div>
      <div class="card-sub">Rank 30d: <span id="live-dvol-rank">{dvol:.0f}</span>%</div>
    </div>
    <div class="card accent2">
      <div class="card-label">Open Trades</div>
      <div class="card-val" id="live-open-trades">{open_trades}</div>
      <div class="card-sub">↑{open_calls} calls · ↓{open_puts} puts</div>
    </div>
    <div class="card warn">
      <div class="card-label">Daily Premium</div>
      <div class="card-val" id="live-daily-prem">${daily_prem:.0f}</div>
      <div class="card-sub">spent today</div>
    </div>
    <div class="card {loss_card_cls}">
      <div class="card-label">Loss Streak</div>
      <div class="card-val {loss_val_cls}" id="live-loss-streak">{loss_streak}</div>
      <div class="card-sub">consecutive</div>
    </div>
  </div>

  <!-- PREMIUM ENGINE STATUS PANEL -->
  <div class="section-head">
    <span class="section-title">⚡ Premium Engine Status</span>
    <div class="section-line"></div>
  </div>
  <div class="premium-grid" id="premium-grid">
    <div class="premium-card" id="prem-f1">
      <div class="premium-badge">F1</div>
      <div class="premium-label">Momentum Confluence</div>
      <div class="premium-val" id="prem-f1-dir">—</div>
      <div class="premium-sub">Score: <span id="prem-f1-score">—</span> &nbsp;|&nbsp; Burst: <span id="prem-f1-burst">—</span></div>
    </div>
    <div class="premium-card" id="prem-f2">
      <div class="premium-badge">F2</div>
      <div class="premium-label">Order Flow</div>
      <div class="premium-val" id="prem-f2-dir">—</div>
      <div class="premium-sub">GEX: <span id="prem-f2-gex">—</span> &nbsp;|&nbsp; PCVR: <span id="prem-f2-pcvr">—</span></div>
    </div>
    <div class="premium-card" id="prem-f3">
      <div class="premium-badge">F3</div>
      <div class="premium-label">Frequency Mode</div>
      <div class="premium-val" id="prem-f3-mode">—</div>
      <div class="premium-sub">Session: <span id="prem-f3-session">—</span> &nbsp;|&nbsp; Opp: <span id="prem-f3-opp">—</span></div>
    </div>
    <div class="premium-card" id="prem-f4">
      <div class="premium-badge">F4</div>
      <div class="premium-label">Vol Surface Arb</div>
      <div class="premium-val" id="prem-f4-shape">—</div>
      <div class="premium-sub">Arbs: <span id="prem-f4-arbs">—</span> &nbsp;|&nbsp; RR25d: <span id="prem-f4-rr">—</span></div>
    </div>
    <div class="premium-card" id="prem-f5">
      <div class="premium-badge">F5</div>
      <div class="premium-label">Confidence Calibrator</div>
      <div class="premium-val" id="prem-f5-wr">—</div>
      <div class="premium-sub">Patterns: <span id="prem-f5-patterns">—</span> &nbsp;|&nbsp; Tracked: <span id="prem-f5-tracked">—</span></div>
    </div>
  </div>

  <!-- Performance -->
  <div class="section-head">
    <span class="section-title">Performance</span>
    <div class="section-line"></div>
  </div>
  <div class="perf-grid">
    <div class="perf-card"><div class="perf-label">Total Trades</div><div class="perf-val">{total_trades}</div></div>
    <div class="perf-card"><div class="perf-label">W / L</div><div class="perf-val">{wins} / {losses}</div></div>
    <div class="perf-card"><div class="perf-label">Win Rate</div><div class="perf-val {wr_cls}">{win_rate:.1f}%</div></div>
    <div class="perf-card"><div class="perf-label">Total PnL</div><div class="perf-val {pnl_cls}">${total_pnl:.2f}</div></div>
    <div class="perf-card"><div class="perf-label">Expectancy</div><div class="perf-val {exp_cls}">${expectancy:.2f}</div></div>
    <div class="perf-card"><div class="perf-label">Profit Factor</div><div class="perf-val {pf_cls}">{pf:.2f}</div></div>
  </div>

  <!-- ETH Price Chart (NEW) -->
  <div class="section-head">
    <span class="section-title">ETH Price</span>
    <div class="section-line"></div>
    <div class="section-actions" style="display:flex;gap:8px;align-items:center;">
      <button id="price-btn-24h" class="export-btn" style="background:rgba(74,240,200,.15);border-color:rgba(74,240,200,.4);color:#4af0c8;" onclick="loadPriceChart(24)">24h</button>
      <button id="price-btn-48h" class="export-btn" onclick="loadPriceChart(48)">48h</button>
      <button id="price-btn-7d"  class="export-btn" onclick="loadPriceChart(168)">7d</button>
    </div>
  </div>
  <div class="chart-wrap" style="position:relative;">
    <canvas id="ethPriceChart" style="height:180px;"></canvas>
    <div id="eth-chart-loading" style="position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:13px;">Loading price data…</div>
  </div>

  <!-- Feature 3: PnL Equity Curve -->
  <div class="section-head">
    <span class="section-title">PnL Equity Curve</span>
    <div class="section-line"></div>
  </div>
  <div class="chart-wrap">
    <canvas id="equityCurve"></canvas>
    {chart_empty}
  </div>

  <!-- Signals Table with export buttons (Feature 4) -->
  <div class="section-head">
    <span class="section-title">Recent Signals</span>
    <div class="section-line"></div>
    <div class="section-actions">
      <a class="export-btn" href="/api/export/signals.csv" download>⬇ CSV</a>
      <a class="export-btn" href="/api/export/signals.json" download>⬇ JSON</a>
    </div>
  </div>

  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>Grade</th><th>Score</th><th>Instrument</th>
          <th>Strategy</th><th>Status</th><th>Generated</th>
        </tr>
      </thead>
      <tbody id="signals-tbody">{rows_html}</tbody>
    </table>
  </div>

  <!-- ── Feature 16: Signal Heatmap Calendar ─────────────────────────── -->
  <div class="section-head" style="margin-top:2rem">
    <span class="section-title">📅 Signal Heatmap <span class="feat-badge">F16</span></span>
    <div class="section-line"></div>
  </div>
  <div class="heatmap-wrap" id="heatmap-grid">
    <div class="heatmap-loading">Loading heatmap…</div>
  </div>
  <div class="heatmap-legend">
    <span>Fewer</span>
    <span class="hm-swatch" style="--i:0.1"></span>
    <span class="hm-swatch" style="--i:0.3"></span>
    <span class="hm-swatch" style="--i:0.6"></span>
    <span class="hm-swatch" style="--i:1.0"></span>
    <span>More</span>
  </div>

  <!-- ── Feature 17: PnL Attribution ────────────────────────────────── -->
  <div class="section-head" style="margin-top:2rem">
    <span class="section-title">📊 P&amp;L Attribution <span class="feat-badge">F17</span></span>
    <div class="section-line"></div>
  </div>
  <div class="attr-grid" id="attr-grid">
    <div class="attr-loading">Loading attribution data…</div>
  </div>

  <!-- ── Feature 18: Quick Backtester ───────────────────────────────── -->
  <div class="section-head" style="margin-top:2rem">
    <span class="section-title">⚡ Quick Backtester <span class="feat-badge">F18</span></span>
    <div class="section-line"></div>
  </div>
  <div class="bt-wrap">
    <div class="bt-controls">
      <div class="bt-row">
        <label>Grades</label>
        <div class="bt-checks" id="bt-grades">
          <label><input type="checkbox" value="A+" checked> A+</label>
          <label><input type="checkbox" value="A" checked> A</label>
          <label><input type="checkbox" value="B"> B</label>
        </div>
      </div>
      <div class="bt-row">
        <label>Bias</label>
        <div class="bt-checks" id="bt-bias">
          <label><input type="checkbox" value="BULLISH" checked> Bullish</label>
          <label><input type="checkbox" value="BEARISH" checked> Bearish</label>
          <label><input type="checkbox" value="NEUTRAL" checked> Neutral</label>
        </div>
      </div>
      <div class="bt-row">
        <label>Min Score</label>
        <input class="bt-input" type="number" id="bt-score-min" value="0" min="0" max="100" step="5">
      </div>
      <div class="bt-row">
        <label>DVOL Rank Min</label>
        <input class="bt-input" type="number" id="bt-dvol-min" value="0" min="0" max="100" step="5">
      </div>
      <div class="bt-row">
        <label>Max Loss Streak</label>
        <input class="bt-input" type="number" id="bt-streak" value="5" min="1" max="20" step="1">
      </div>
      <div class="bt-actions">
        <button class="bt-btn" onclick="runBacktest()">▶ Run Backtest</button>
        <button class="bt-btn bt-btn-sec" onclick="loadPresets()">Presets</button>
      </div>
    </div>
    <div class="bt-results" id="bt-results">
      <div class="bt-placeholder">Configure filters and click Run Backtest</div>
    </div>
  </div>
  <div id="bt-presets-panel" class="bt-presets-panel" style="display:none"></div>

  <!-- ── Feature 19: Instrument Watchlist ───────────────────────────── -->
  <div class="section-head" style="margin-top:2rem">
    <span class="section-title">👁 Watchlist <span class="feat-badge">F19</span></span>
    <div class="section-line"></div>
    <div class="section-actions">
      <button class="export-btn" onclick="toggleWatchlistForm()">+ Add Watch</button>
    </div>
  </div>
  <div id="wl-form" class="wl-form" style="display:none">
    <input class="wl-input" id="wl-label"    placeholder="Label (required)">
    <input class="wl-input" id="wl-instr"    placeholder="Instrument filter (optional)">
    <select class="wl-input" id="wl-grade">
      <option value="B">Min Grade: B</option>
      <option value="A">Min Grade: A</option>
      <option value="A+">Min Grade: A+</option>
    </select>
    <input class="wl-input" id="wl-score"    type="number" placeholder="Min Score (0)" min="0" max="100">
    <input class="wl-input" id="wl-dvol"     type="number" placeholder="Min DVOL Rank (0)" min="0" max="100">
    <select class="wl-input" id="wl-bias">
      <option value="">Any Bias</option>
      <option value="BULLISH">Bullish</option>
      <option value="BEARISH">Bearish</option>
      <option value="NEUTRAL">Neutral</option>
    </select>
    <label class="wl-check"><input type="checkbox" id="wl-oneshot" checked> One-shot (fire once)</label>
    <button class="bt-btn" onclick="addWatchItem()">Add Item</button>
  </div>
  <div id="wl-list" class="wl-list">
    <div class="attr-loading">Loading watchlist…</div>
  </div>

  <!-- ── Feature 20: Multi-Timeframe Regime Panel ───────────────────── -->
  <div class="section-head" style="margin-top:2rem">
    <span class="section-title">🕐 Multi-TF Regime <span class="feat-badge">F20</span></span>
    <div class="section-line"></div>
  </div>
  <div id="mtf-grid" class="mtf-grid">
    <div class="attr-loading">Loading regime data…</div>
  </div>
  <div id="mtf-summary" class="mtf-summary"></div>

  <footer>
    <span>ETH Signal Bot · Flask Dashboard · 20 Premium Features</span>
    <span id="footer-sse">SSE connecting…</span>
  </footer>

</div>

<!-- Feature 2: Signal Detail Modal -->
<div class="modal-overlay" id="signalModal" onclick="closeModalOverlay(event)">
  <div class="modal">
    <button class="modal-close" onclick="document.getElementById('signalModal').classList.remove('open')">✕</button>
    <div id="modal-content"><div class="modal-loading">Loading…</div></div>
  </div>
</div>

<script>
/* ── Feature 8: Dark / Light mode ── */
(function(){{
  var saved = localStorage.getItem('eth-bot-theme') || 'dark';
  document.documentElement.setAttribute('data-theme', saved);
  var btn = document.getElementById('theme-toggle');
  if (btn) btn.textContent = saved === 'dark' ? '☀ Light' : '🌙 Dark';
}})();
function toggleTheme(){{
  var el   = document.documentElement;
  var cur  = el.getAttribute('data-theme');
  var next = cur === 'dark' ? 'light' : 'dark';
  el.setAttribute('data-theme', next);
  localStorage.setItem('eth-bot-theme', next);
  document.getElementById('theme-toggle').textContent =
    next === 'dark' ? '☀ Light' : '🌙 Dark';
}}

/* ── Feature 1: SSE Live Updates ── */
(function(){{
  function connect(){{
    var src = new EventSource('/api/stream');
    src.onmessage = function(e){{
      try {{
        var d = JSON.parse(e.data);
        function set(id,v){{ var el=document.getElementById(id); if(el) el.textContent=v; }}
        if(d.eth_spot      !== undefined) set('live-eth-spot',    '$'+Math.round(d.eth_spot).toLocaleString());
        if(d.dvol_current  !== undefined) set('live-dvol-cur',    d.dvol_current.toFixed(1));
        if(d.dvol_rank     !== undefined) set('live-dvol-rank',   Math.round(d.dvol_rank));
        if(d.open_trades   !== undefined) set('live-open-trades', d.open_trades);
        if(d.daily_premium !== undefined) set('live-daily-prem',  '$'+Math.round(d.daily_premium));
        if(d.loss_streak   !== undefined) set('live-loss-streak', d.loss_streak);
        if(d.last_scan     && d.last_scan.length > 1)
          set('last-scan-ts', 'Last scan: '+d.last_scan);
        set('footer-sse', 'SSE ✓ '+new Date().toLocaleTimeString());
      }} catch(err){{}}
    }};
    src.onerror = function(){{
      src.close();
      document.getElementById('footer-sse').textContent = 'SSE reconnecting…';
      setTimeout(connect, 10000);
    }};
  }}
  connect();
}})();

/* ── PREMIUM ENGINE: poll /api/premium/status every 15s ── */
(function(){{
  function cls(elId, val, map){{
    var el = document.getElementById(elId);
    if (!el) return;
    el.className = 'premium-val';
    for (var k in map) {{ if (val && val.toString().toUpperCase().indexOf(k.toUpperCase()) >= 0) {{ el.classList.add(map[k]); break; }} }}
  }}
  function set(id,v){{ var el=document.getElementById(id); if(el) el.textContent=v; }}
  function updatePremium(){{
    fetch('/api/premium/status').then(function(r){{ return r.json(); }}).then(function(p){{
      var f = p.features || {{}};
      var m  = f.f1_momentum_confluence || {{}};
      var of = f.f2_orderflow || {{}};
      var fr = f.f3_frequency_mode || {{}};
      var va = f.f4_vol_surface_arb || {{}};
      var ca = f.f5_calibration || {{}};
      set('prem-f1-dir',  m.direction || '—');
      cls('prem-f1-dir',  m.direction, {{BULLISH:'bullish',BEARISH:'bearish',MIXED:'conservative'}});
      set('prem-f1-score', m.score !== undefined ? (m.score*100).toFixed(0)+'%' : '—');
      set('prem-f1-burst', m.burst ? '🔥 YES' : 'no');
      set('prem-f2-dir',  (of.direction||'—') + (of.aggressive_entry ? ' ⚡' : ''));
      cls('prem-f2-dir',  of.direction, {{BULLISH:'bullish',BEARISH:'bearish',NEUTRAL:'conservative'}});
      set('prem-f2-gex',  of.gex_sign || '—');
      set('prem-f2-pcvr', of.pcvr !== undefined ? of.pcvr.toFixed(2) : '—');
      set('prem-f3-mode', fr.mode || '—');
      cls('prem-f3-mode', fr.mode, {{AGGRESSIVE:'aggressive',NORMAL:'bullish',CONSERVATIVE:'conservative'}});
      set('prem-f3-session', fr.session || '—');
      set('prem-f3-opp', fr.opportunity !== undefined ? (fr.opportunity*100).toFixed(0)+'%' : '—');
      set('prem-f4-shape', va.term_shape || '—');
      set('prem-f4-arbs',  va.arb_count !== undefined ? va.arb_count : '—');
      set('prem-f4-rr',    va.rr_25d !== null && va.rr_25d !== undefined ? va.rr_25d.toFixed(1)+'v' : '—');
      var wr = ca.avg_win_rate;
      set('prem-f5-wr',      wr !== undefined ? (wr*100).toFixed(1)+'% WR' : 'No data');
      cls('prem-f5-wr',      wr >= 0.60 ? 'BULLISH' : (wr < 0.45 ? 'BEARISH' : 'NORMAL'), {{BULLISH:'bullish',BEARISH:'bearish',NORMAL:'conservative'}});
      set('prem-f5-patterns', ca.trusted_patterns !== undefined ? ca.trusted_patterns+'✓' : '—');
      set('prem-f5-tracked',  ca.total_signals_tracked !== undefined ? ca.total_signals_tracked : '—');
    }}).catch(function(){{}});
  }}
  updatePremium();
  setInterval(updatePremium, 15000);
}})();

/* ── ETH Price Chart (NEW) ── */
(function(){{
  var _priceChart = null;
  var _activePriceBtn = 'price-btn-24h';

  window.loadPriceChart = function(limit){{
    // Update active button style
    ['price-btn-24h','price-btn-48h','price-btn-7d'].forEach(function(id){{
      var el = document.getElementById(id);
      if(!el) return;
      el.style.background = '';  el.style.borderColor = ''; el.style.color = '#5b6888';
    }});
    var btnId = limit===24 ? 'price-btn-24h' : limit===48 ? 'price-btn-48h' : 'price-btn-7d';
    var btn = document.getElementById(btnId);
    if(btn){{ btn.style.background='rgba(74,240,200,.15)'; btn.style.borderColor='rgba(74,240,200,.4)'; btn.style.color='#4af0c8'; }}

    var loader = document.getElementById('eth-chart-loading');
    if(loader) loader.style.display='flex';

    fetch('/api/price_history?limit='+limit)
      .then(function(r){{ return r.json(); }})
      .then(function(klines){{
        if(loader) loader.style.display='none';
        if(!klines || !klines.length){{
          if(loader){{ loader.textContent='Price data unavailable'; loader.style.display='flex'; }}
          return;
        }}
        var labels  = klines.map(function(k){{ return k.t; }});
        var closes  = klines.map(function(k){{ return k.c; }});
        var highs   = klines.map(function(k){{ return k.h; }});
        var lows    = klines.map(function(k){{ return k.l; }});
        var first   = closes[0], last = closes[closes.length-1];
        var lineCol = last >= first ? '#4af0c8' : '#f43f5e';
        var fillCol = last >= first ? 'rgba(74,240,200,0.06)' : 'rgba(244,63,94,0.06)';

        var ctx = document.getElementById('ethPriceChart');
        if(!ctx) return;
        if(_priceChart) _priceChart.destroy();
        _priceChart = new Chart(ctx, {{
          type: 'line',
          data: {{ labels: labels, datasets:[{{
            label: 'ETH Close', data: closes,
            borderColor: lineCol, backgroundColor: fillCol,
            fill: true, tension: 0.3,
            pointRadius: limit <= 48 ? 2 : 0, pointHoverRadius: 4, borderWidth: 1.5,
          }},{{
            label: 'High', data: highs,
            borderColor: 'rgba(52,211,153,0.2)', backgroundColor:'transparent',
            fill:false, tension:0.3, pointRadius:0, borderWidth:1, borderDash:[3,3],
          }},{{
            label: 'Low', data: lows,
            borderColor: 'rgba(244,63,94,0.2)', backgroundColor:'transparent',
            fill:false, tension:0.3, pointRadius:0, borderWidth:1, borderDash:[3,3],
          }}]}},
          options:{{
            responsive:true, maintainAspectRatio:false,
            interaction:{{intersect:false, mode:'index'}},
            plugins:{{
              legend:{{display:false}},
              tooltip:{{
                backgroundColor:'#0d1117', borderColor:'#1e2535', borderWidth:1,
                titleColor:'#dde3f0', bodyColor:'#5b6888',
                callbacks:{{
                  label: function(ctx){{
                    return ' $'+ctx.parsed.y.toLocaleString(undefined,{{minimumFractionDigits:0,maximumFractionDigits:0}});
                  }}
                }}
              }},
            }},
            scales:{{
              x:{{ ticks:{{color:'#5b6888',font:{{family:'JetBrains Mono',size:10}},maxTicksLimit:8}},
                   grid:{{color:'rgba(255,255,255,0.04)'}} }},
              y:{{ ticks:{{color:'#5b6888',font:{{family:'JetBrains Mono',size:10}},
                          callback:function(v){{return '$'+v.toLocaleString();}}}},
                   grid:{{color:'rgba(255,255,255,0.04)'}} }},
            }},
          }},
        }});
      }}).catch(function(){{
        if(loader){{ loader.textContent='Price fetch failed'; loader.style.display='flex'; }}
      }});
  }};

  // Auto-load on page ready
  window.loadPriceChart(24);
  // Refresh every 5 min
  setInterval(function(){{ window.loadPriceChart(24); }}, 300000);
}})();

/* ── Feature 3: PnL Equity Curve (Chart.js) ── */
(function(){{
  var labels = {chart_labels};
  var data   = {chart_data};
  if (!data.length) return;
  var ctx = document.getElementById('equityCurve');
  if (!ctx) return;
  var lastVal = data[data.length-1] || 0;
  var lineCol = lastVal >= 0 ? '#34d399' : '#f43f5e';
  var fillCol = lastVal >= 0 ? 'rgba(52,211,153,0.08)' : 'rgba(244,63,94,0.08)';
  new Chart(ctx, {{
    type: 'line',
    data: {{ labels:labels, datasets:[{{
      label:'Cumulative PnL (USD)', data:data,
      borderColor:lineCol, backgroundColor:fillCol,
      fill:true, tension:0.35,
      pointRadius: data.length < 30 ? 3 : 0, pointHoverRadius:5, borderWidth:2,
    }}]}},
    options:{{
      responsive:true, maintainAspectRatio:false,
      interaction:{{intersect:false, mode:'index'}},
      plugins:{{
        legend:{{display:false}},
        tooltip:{{backgroundColor:'#0d1117',borderColor:'#1e2535',borderWidth:1,
                  titleColor:'#dde3f0',bodyColor:'#5b6888'}},
      }},
      scales:{{
        x:{{ ticks:{{color:'#5b6888',font:{{family:'JetBrains Mono',size:10}}}},
             grid:{{color:'rgba(255,255,255,0.05)'}} }},
        y:{{ ticks:{{color:'#5b6888',font:{{family:'JetBrains Mono',size:10}},
                    callback: function(v){{ return '$'+v.toFixed(0); }} }},
             grid:{{color:'rgba(255,255,255,0.05)'}} }},
      }},
    }},
  }});
}})();

/* ── Feature 2: Signal Detail Modal ── */
document.querySelectorAll('.signal-row').forEach(function(row){{
  row.addEventListener('click', function(){{
    var sid = this.dataset.sid;
    if(!sid) return;
    document.getElementById('signalModal').classList.add('open');
    document.getElementById('modal-content').innerHTML =
      '<div class="modal-loading">Loading signal details…</div>';
    fetch('/api/signals/'+sid)
      .then(function(r){{ return r.ok ? r.json() : Promise.reject(r.status); }})
      .then(function(s){{
        var grade = s.grade || '—';
        var gcMap = {{'A+':'grade-aplus','A':'grade-a','B':'grade-b'}};
        var gc    = gcMap[grade] || 'grade-fail';
        var ep    = (s.adjusted_entry_price || s.entry_price || 0).toFixed(4);
        var fields = [
          ['Signal ID',   s.signal_id || '—'],
          ['Instrument',  s.instrument_name || '—'],
          ['Strategy',    (s.strategy||'').replace(/_/g,' ').replace(/\\b./g,function(c){{return c.toUpperCase();}})],
          ['Grade',       '<span class="badge '+gc+'">'+grade+'</span>'],
          ['Score',       (+(s.score||0)).toFixed(1)+'/100'],
          ['Status',      s.status || '—'],
          ['Bias',        s.bias || '—'],
          ['Regime',      s.regime || '—'],
          ['Entry Price', ep+' ETH'],
          ['Stop Loss',   (+(s.stop_loss_price||0)).toFixed(4)+' ETH'],
          ['Target 1',    (+(s.target_1_price||0)).toFixed(4)+' ETH'],
          ['Target 2',    (+(s.target_2_price||0)).toFixed(4)+' ETH'],
          ['IV',          s.mark_iv ? (+(s.mark_iv)).toFixed(1)+'%' : '—'],
          ['DVOL Rank',   s.dvol_rank_30d ? Math.round(s.dvol_rank_30d)+'%' : '—'],
          ['ETH Spot',    s.eth_spot ? '$'+(+s.eth_spot).toLocaleString() : '—'],
          ['Unit Size',   s.unit_size_usd ? '$'+(+s.unit_size_usd).toFixed(0) : '—'],
          ['Generated',   (s.generated_at||'').slice(0,19)],
        ];
        var html = '<div class="modal-title"><span class="badge '+gc+'">'+grade+'</span>'+(s.instrument_name||'Signal Detail')+'</div>';
        html += '<div class="modal-grid">';
        fields.forEach(function(f){{
          html += '<div class="modal-field"><div class="modal-field-label">'+f[0]+'</div><div class="modal-field-val">'+f[1]+'</div></div>';
        }});
        html += '</div>';
        document.getElementById('modal-content').innerHTML = html;
      }})
      .catch(function(){{
        document.getElementById('modal-content').innerHTML =
          '<div class="modal-loading">Details not available for this signal.</div>';
      }});
  }});
}});
function closeModalOverlay(e){{
  if(e.target.classList.contains('modal-overlay'))
    e.target.classList.remove('open');
}}
document.addEventListener('keydown', function(e){{
  if(e.key==='Escape')
    document.getElementById('signalModal').classList.remove('open');
}});

/* ── Feature 16: Signal Heatmap Calendar ──────────────────────────────── */
(function(){{
  function loadHeatmap(){{
    fetch('/api/analytics/heatmap?days=35')
      .then(function(r){{ return r.json(); }})
      .then(function(d){{
        var grid = document.getElementById('heatmap-grid');
        if (!d.days || !d.days.length){{
          grid.innerHTML = '<div class="heatmap-loading">No signal history yet</div>';
          return;
        }}
        var html = '';
        d.days.forEach(function(day){{
          var intensity = day.intensity || 0;
          var pnl = day.pnl_usd >= 0
            ? '+$' + day.pnl_usd.toFixed(0)
            : '-$' + Math.abs(day.pnl_usd).toFixed(0);
          var tip = day.date + '  |  ' + day.total + ' signals  |  '
            + day.wins + 'W / ' + day.losses + 'L  |  PnL: ' + pnl;
          html += '<div class="hm-day" style="--i:' + intensity + '" title="' + tip + '"></div>';
        }});
        grid.innerHTML = html;
      }})
      .catch(function(){{ /* no auth or no data */ }});
  }}
  loadHeatmap();
  setInterval(loadHeatmap, 120000);
}})();

/* ── Feature 17: PnL Attribution ──────────────────────────────────────── */
(function(){{
  function renderAttrTable(title, rows){{
    if (!rows || !rows.length) return '';
    var html = '<div class="attr-card"><div class="attr-title">' + title + '</div>';
    rows.slice(0,6).forEach(function(r){{
      var pnlCls = r.total_pnl >= 0 ? 'attr-pos' : 'attr-neg';
      html += '<div class="attr-row">'
        + '<span class="attr-label">' + r.label + '</span>'
        + '<span class="attr-val ' + pnlCls + '">'
        + '$' + r.total_pnl.toFixed(0) + '&nbsp; '
        + (r.win_rate * 100).toFixed(0) + '%WR&nbsp; '
        + r.trades + 't'
        + '</span></div>';
    }});
    return html + '</div>';
  }}
  function loadAttribution(){{
    fetch('/api/analytics/pnl_attribution')
      .then(function(r){{ return r.json(); }})
      .then(function(d){{
        var grid = document.getElementById('attr-grid');
        var html = renderAttrTable('By Strategy', d.by_strategy)
          + renderAttrTable('By Grade',    d.by_grade)
          + renderAttrTable('By Bias',     d.by_bias)
          + renderAttrTable('By Regime',   d.by_regime);
        if (d.summary){{
          html += '<div class="attr-card"><div class="attr-title">Summary</div>'
            + '<div class="attr-row"><span class="attr-label">Best Strategy</span><span class="attr-val attr-pos">' + d.summary.best_strategy + '</span></div>'
            + '<div class="attr-row"><span class="attr-label">Worst Strategy</span><span class="attr-val attr-neg">' + d.summary.worst_strategy + '</span></div>'
            + '<div class="attr-row"><span class="attr-label">Best Grade WR</span><span class="attr-val attr-pos">' + d.summary.best_grade + '</span></div>'
            + '<div class="attr-row"><span class="attr-label">Most Active Bias</span><span class="attr-val">' + d.summary.most_trades_bias + '</span></div>'
            + '</div>';
        }}
        grid.innerHTML = html || '<div class="attr-loading">No closed trades for attribution</div>';
      }})
      .catch(function(){{ }});
  }}
  loadAttribution();
  setInterval(loadAttribution, 60000);
}})();

/* ── Feature 18: Quick Backtester ─────────────────────────────────────── */
function getChecked(containerId){{
  return Array.from(document.querySelectorAll('#' + containerId + ' input:checked'))
    .map(function(el){{ return el.value; }});
}}
function runBacktest(){{
  var filters = {{
    grade_filter:    getChecked('bt-grades'),
    bias_filter:     getChecked('bt-bias'),
    score_min:       parseFloat(document.getElementById('bt-score-min').value) || 0,
    dvol_rank_min:   parseFloat(document.getElementById('bt-dvol-min').value) || 0,
    max_loss_streak: parseInt(document.getElementById('bt-streak').value)   || 99,
  }};
  var res = document.getElementById('bt-results');
  res.innerHTML = '<div class="bt-placeholder">Running backtest…</div>';
  fetch('/api/backtest', {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify(filters),
  }})
  .then(function(r){{ return r.json(); }})
  .then(function(d){{
    var pnlCls  = d.total_pnl >= 0 ? 'color:var(--pos)' : 'color:var(--neg)';
    var sharpeC = d.sharpe   >= 1.0 ? 'color:var(--pos)' : (d.sharpe < 0 ? 'color:var(--neg)' : '');
    var ddCls   = d.max_drawdown < 0 ? 'color:var(--neg)' : '';
    var stats = [
      ['Trades',      d.trades],
      ['Win Rate',    (d.win_rate * 100).toFixed(1) + '%'],
      ['Total PnL',   '$' + d.total_pnl.toFixed(2)],
      ['Avg PnL',     '$' + d.avg_pnl.toFixed(2)],
      ['Max DD',      '$' + d.max_drawdown.toFixed(2)],
      ['Sharpe',      d.sharpe.toFixed(2)],
      ['Prof Factor', d.profit_factor === 99 ? '∞' : d.profit_factor.toFixed(2)],
      ['Source Sigs', d.source_signals],
    ];
    var html = '<div class="bt-stats-grid">';
    stats.forEach(function(s){{
      var style = '';
      if (s[0]==='Total PnL' || s[0]==='Avg PnL') style = pnlCls;
      if (s[0]==='Sharpe')   style = sharpeC;
      if (s[0]==='Max DD')   style = ddCls;
      html += '<div class="bt-stat">'
        + '<div class="bt-stat-label">' + s[0] + '</div>'
        + '<div class="bt-stat-val" style="' + style + '">' + s[1] + '</div>'
        + '</div>';
    }});
    html += '</div>';
    if (d.equity_curve && d.equity_curve.length > 1){{
      html += '<canvas id="btCurve" style="margin-top:12px;height:80px;width:100%"></canvas>';
    }}
    res.innerHTML = html;
    if (d.equity_curve && d.equity_curve.length > 1){{
      var ctx = document.getElementById('btCurve');
      var last = d.equity_curve[d.equity_curve.length - 1];
      new Chart(ctx, {{
        type:'line',
        data:{{ labels: d.equity_curve.map(function(_,i){{return i+1;}}),
                datasets:[{{data: d.equity_curve, borderColor: last >= 0 ? '#34d399' : '#f43f5e',
                  backgroundColor: last >= 0 ? 'rgba(52,211,153,0.08)' : 'rgba(244,63,94,0.08)',
                  fill:true, tension:0.3, pointRadius:0, borderWidth:1.5}}] }},
        options:{{ responsive:true, maintainAspectRatio:false,
          plugins:{{legend:{{display:false}}}},
          scales:{{ x:{{display:false}}, y:{{ticks:{{color:'#5b6888',font:{{size:9}}}},grid:{{color:'rgba(255,255,255,0.04)'}}}} }} }}
      }});
    }}
  }})
  .catch(function(){{ document.getElementById('bt-results').innerHTML = '<div class="bt-placeholder">Backtest error — no data available</div>'; }});
}}
function loadPresets(){{
  var panel = document.getElementById('bt-presets-panel');
  if (panel.style.display !== 'none'){{ panel.style.display='none'; return; }}
  fetch('/api/backtest/presets')
    .then(function(r){{ return r.json(); }})
    .then(function(d){{
      var html = '';
      (d.presets || []).forEach(function(p){{
        html += '<button class="bt-preset-btn" title="' + p.description + '" onclick="applyPreset(' + JSON.stringify(p.filters) + ')">' + p.name + '</button>';
      }});
      panel.innerHTML = html;
      panel.style.display = 'flex';
    }})
    .catch(function(){{}});
}}
function applyPreset(filters){{
  ['bt-grades','bt-bias'].forEach(function(id){{
    document.querySelectorAll('#' + id + ' input').forEach(function(cb){{
      cb.checked = true;
    }});
  }});
  if (filters.grade_filter){{
    document.querySelectorAll('#bt-grades input').forEach(function(cb){{
      cb.checked = filters.grade_filter.indexOf(cb.value) >= 0;
    }});
  }}
  if (filters.bias_filter){{
    document.querySelectorAll('#bt-bias input').forEach(function(cb){{
      cb.checked = filters.bias_filter.indexOf(cb.value) >= 0;
    }});
  }}
  if (filters.score_min !== undefined)
    document.getElementById('bt-score-min').value = filters.score_min;
  if (filters.dvol_rank_min !== undefined)
    document.getElementById('bt-dvol-min').value  = filters.dvol_rank_min;
  document.getElementById('bt-presets-panel').style.display='none';
  runBacktest();
}}

/* ── Feature 19: Watchlist ────────────────────────────────────────────── */
function loadWatchlist(){{
  fetch('/api/watchlist')
    .then(function(r){{ return r.json(); }})
    .then(function(d){{
      var list = document.getElementById('wl-list');
      var items = d.items || [];
      if (!items.length){{
        list.innerHTML = '<div class="wl-empty">No watch items yet — click + Add Watch to create one</div>';
        return;
      }}
      var html = '';
      items.forEach(function(item){{
        var disabledCls = item.enabled ? '' : ' wl-disabled';
        var conds = 'Grade ≥ ' + item.grade_min;
        if (item.score_min > 0)      conds += ' | Score ≥ ' + item.score_min;
        if (item.dvol_rank_min > 0)  conds += ' | DVOL ≥ ' + item.dvol_rank_min;
        if (item.bias)               conds += ' | Bias: ' + item.bias;
        if (item.instrument)         conds += ' | Instr: ' + item.instrument;
        var fired = item.triggered_count
          ? '🔔 ' + item.triggered_count + ' fired'
          : 'not triggered';
        html += '<div class="wl-item' + disabledCls + '">'
          + '<span class="wl-item-label">' + item.label + (item.one_shot ? ' <small style="color:var(--muted)">[1×]</small>' : '') + '</span>'
          + '<span class="wl-item-conds">' + conds + '</span>'
          + '<span class="wl-item-count">' + fired + '</span>'
          + '<button class="wl-item-del" onclick="deleteWatchItem(\'' + item.watch_id + '\')">✕</button>'
          + '</div>';
      }});
      list.innerHTML = html;
    }})
    .catch(function(){{}});
}}
function toggleWatchlistForm(){{
  var f = document.getElementById('wl-form');
  f.style.display = f.style.display === 'none' ? 'flex' : 'none';
}}
function addWatchItem(){{
  var label = document.getElementById('wl-label').value.trim();
  if (!label){{ alert('Label is required'); return; }}
  var data = {{
    label:         label,
    instrument:    document.getElementById('wl-instr').value.trim() || null,
    grade_min:     document.getElementById('wl-grade').value,
    score_min:     parseFloat(document.getElementById('wl-score').value) || 0,
    dvol_rank_min: parseFloat(document.getElementById('wl-dvol').value) || 0,
    bias:          document.getElementById('wl-bias').value || null,
    one_shot:      document.getElementById('wl-oneshot').checked,
  }};
  fetch('/api/watchlist', {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify(data),
  }})
  .then(function(r){{ return r.json(); }})
  .then(function(){{
    document.getElementById('wl-label').value = '';
    document.getElementById('wl-instr').value = '';
    document.getElementById('wl-form').style.display = 'none';
    loadWatchlist();
  }})
  .catch(function(){{}});
}}
function deleteWatchItem(watchId){{
  fetch('/api/watchlist/' + watchId, {{method:'DELETE'}})
    .then(function(){{ loadWatchlist(); }})
    .catch(function(){{}});
}}
loadWatchlist();
setInterval(loadWatchlist, 30000);

/* ── Feature 20: Multi-TF Regime ──────────────────────────────────────── */
(function(){{
  function regimeColor(r){{
    return {{EXTREME_VOL:'#f43f5e',HIGH_VOL:'#f59e0b',NORMAL:'#34d399',LOW_VOL:'#5b6888'}}[r] || 'var(--muted)';
  }}
  function loadMultiTF(){{
    fetch('/api/regime/multi')
      .then(function(r){{ return r.json(); }})
      .then(function(d){{
        var frames = d.timeframes || [];
        var grid   = document.getElementById('mtf-grid');
        if (!frames.length){{
          grid.innerHTML = '<div class="attr-loading">No regime data yet</div>';
          return;
        }}
        var html = '';
        frames.forEach(function(f){{
          var wr = f.win_rate > 0 ? (f.win_rate*100).toFixed(0)+'% WR' : '—';
          var alignCls = f.alignment || '—';
          html += '<div class="mtf-card">'
            + '<div class="mtf-window">' + f.window + ' &middot; ' + f.label + '</div>'
            + '<div class="mtf-regime ' + f.regime + '" style="color:' + regimeColor(f.regime) + '">' + f.regime.replace('_',' ') + '</div>'
            + '<div class="mtf-meta">'
            + 'Signals: ' + f.signal_count + '&nbsp;|&nbsp;'
            + 'DVOL Rank: ' + f.avg_dvol_rank + '<br>'
            + 'Avg Score: ' + f.avg_score + '&nbsp;|&nbsp;'
            + 'Bias: ' + f.dominant_bias + '&nbsp;|&nbsp;'
            + wr
            + '</div>'
            + '<span class="mtf-align ' + alignCls + '">' + alignCls + '</span>'
            + '</div>';
        }});
        grid.innerHTML = html;
        var summary = document.getElementById('mtf-summary');
        var modeCls = 'mode-' + (d.recommended_mode || 'NORMAL');
        summary.innerHTML = ''
          + '<div class="mtf-sum-item"><span class="mtf-sum-label">Overall Alignment</span><span class="mtf-sum-val">' + (d.overall_alignment||'—') + '</span></div>'
          + '<div class="mtf-sum-item"><span class="mtf-sum-label">Alignment Score</span><span class="mtf-sum-val">' + ((d.alignment_score||0)*100).toFixed(0) + '%</span></div>'
          + '<div class="mtf-sum-item"><span class="mtf-sum-label">Recommended Mode</span><span class="mtf-sum-val ' + modeCls + '">' + (d.recommended_mode||'—') + '</span></div>';
      }})
      .catch(function(){{}});
  }}
  loadMultiTF();
  setInterval(loadMultiTF, 30000);
}})();
</script>
</body>
</html>"""
