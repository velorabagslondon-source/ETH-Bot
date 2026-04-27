"""
app/alerts/alert_manager.py

Feature 13 — Configurable Threshold Alert Manager
==================================================

Monitors live dashboard state and fires configurable alerts when thresholds
are crossed. Alerts are dispatched via:
    • Registered webhook URLs (HTTP POST — same format as app/utils/webhook.py)
    • Optional Telegram message (if telegram_fn is injected)
    • Alert log (always — queryable via GET /api/alerts)

Built-in alert rules (all configurable via environment variables):
    ALERT_DVOL_SPIKE_PCT      — fire if DVOL rises N% in one scan (default 15)
    ALERT_LOSS_STREAK         — fire if loss streak >= N (default 3)
    ALERT_PNL_DRAWDOWN_USD    — fire if total PnL drops below -$N (default 500)
    ALERT_EVENT_RISK          — fire when event-risk gate activates (default on)
    ALERT_SCORE_DROP          — fire if avg last-10 score drops below N (default 45)

Usage (called from scheduler.py after each scan):
    from app.alerts.alert_manager import AlertManager
    alert_mgr = AlertManager()
    alert_mgr.evaluate(dashboard_state)

Admin API (routes registered in routes.py):
    GET  /api/alerts                — recent alert log (last 100)
    GET  /api/alerts/rules          — current rule config
    POST /api/alerts/rules          — update rule thresholds at runtime
    POST /api/alerts/webhook        — register a new webhook URL
    DELETE /api/alerts/webhook      — remove a webhook URL
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional

import requests

from app.logger import get_logger

log = get_logger("alert_manager")
UTC = timezone.utc


# ── Alert record ───────────────────────────────────────────────────────────

@dataclass
class Alert:
    rule:      str                # e.g. "LOSS_STREAK"
    severity:  str                # "INFO" | "WARNING" | "CRITICAL"
    message:   str
    value:     float              # current metric value
    threshold: float              # threshold that was crossed
    fired_at:  str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict:
        return asdict(self)


# ── Rule configuration ─────────────────────────────────────────────────────

@dataclass
class AlertRules:
    dvol_spike_pct:    float = float(os.environ.get("ALERT_DVOL_SPIKE_PCT",   15.0))
    loss_streak:       int   = int(os.environ.get("ALERT_LOSS_STREAK",        3))
    pnl_drawdown_usd:  float = float(os.environ.get("ALERT_PNL_DRAWDOWN_USD", 500.0))
    event_risk:        bool  = os.environ.get("ALERT_EVENT_RISK", "1") == "1"
    score_drop_below:  float = float(os.environ.get("ALERT_SCORE_DROP",       45.0))
    cooldown_seconds:  int   = int(os.environ.get("ALERT_COOLDOWN_SECONDS",   300))

    def to_dict(self) -> dict:
        return asdict(self)

    def update(self, data: dict) -> None:
        for k, v in data.items():
            if hasattr(self, k):
                try:
                    field_type = type(getattr(self, k))
                    setattr(self, k, field_type(v))
                except (TypeError, ValueError):
                    pass


# ── Alert Manager ──────────────────────────────────────────────────────────

class AlertManager:
    """
    Evaluates dashboard state against alert rules after every scan.
    Thread-safe — safe to call from the async scheduler thread.
    """

    MAX_LOG_SIZE = 200  # ring-buffer cap

    def __init__(self) -> None:
        self.rules:       AlertRules         = AlertRules()
        self._log:        List[Alert]        = []
        self._cooldowns:  Dict[str, float]   = {}   # rule -> last_fired monotonic
        self._webhooks:   List[str]          = []
        self._telegram_fn: Optional[Callable[[str], None]] = None
        self._lock        = threading.Lock()

        # Previous-scan values for delta-based rules
        self._prev_dvol: Optional[float] = None

    # ── Dependency injection ───────────────────────────────────────────────

    def set_telegram_fn(self, fn: Callable[[str], None]) -> None:
        """Inject a callable that sends a Telegram message."""
        self._telegram_fn = fn

    def add_webhook(self, url: str) -> None:
        with self._lock:
            if url not in self._webhooks:
                self._webhooks.append(url)

    def remove_webhook(self, url: str) -> bool:
        with self._lock:
            if url in self._webhooks:
                self._webhooks.remove(url)
                return True
        return False

    def list_webhooks(self) -> List[str]:
        with self._lock:
            return list(self._webhooks)

    # ── Core evaluation ───────────────────────────────────────────────────

    def evaluate(self, state: dict) -> List[Alert]:
        """
        Evaluate all rules against current dashboard state.
        Returns list of newly fired alerts (may be empty).
        """
        fired: List[Alert] = []

        perf      = state.get("performance", {})
        portfolio = state.get("portfolio", {})
        signals   = state.get("recent_signals", [])

        dvol_now      = float(state.get("dvol_current", 0) or 0)
        loss_streak   = int(portfolio.get("loss_streak", 0) or 0)
        total_pnl     = float(perf.get("total_pnl_usd", 0) or 0)
        event_active  = bool(state.get("event_risk_active", False))

        # ── Rule 1: DVOL spike ─────────────────────────────────────────
        if self._prev_dvol is not None and dvol_now > 0:
            delta_pct = (dvol_now - self._prev_dvol) / max(self._prev_dvol, 1) * 100
            if delta_pct >= self.rules.dvol_spike_pct:
                a = Alert(
                    rule="DVOL_SPIKE",
                    severity="WARNING",
                    message=(
                        f"DVOL spiked {delta_pct:.1f}% in one scan "
                        f"({self._prev_dvol:.1f} → {dvol_now:.1f})"
                    ),
                    value=delta_pct,
                    threshold=self.rules.dvol_spike_pct,
                )
                fired.append(a)

        self._prev_dvol = dvol_now if dvol_now > 0 else self._prev_dvol

        # ── Rule 2: Loss streak ────────────────────────────────────────
        if loss_streak >= self.rules.loss_streak:
            a = Alert(
                rule="LOSS_STREAK",
                severity="CRITICAL",
                message=f"Loss streak reached {loss_streak} consecutive losses.",
                value=float(loss_streak),
                threshold=float(self.rules.loss_streak),
            )
            fired.append(a)

        # ── Rule 3: PnL drawdown ───────────────────────────────────────
        if total_pnl <= -abs(self.rules.pnl_drawdown_usd):
            a = Alert(
                rule="PNL_DRAWDOWN",
                severity="CRITICAL",
                message=f"Total PnL is ${total_pnl:.2f} — below drawdown threshold.",
                value=total_pnl,
                threshold=-abs(self.rules.pnl_drawdown_usd),
            )
            fired.append(a)

        # ── Rule 4: Event risk gate ────────────────────────────────────
        if self.rules.event_risk and event_active:
            reason = state.get("event_risk_reason", "unknown reason")
            a = Alert(
                rule="EVENT_RISK",
                severity="INFO",
                message=f"Event risk gate activated: {reason}",
                value=1.0,
                threshold=1.0,
            )
            fired.append(a)

        # ── Rule 5: Score drop ────────────────────────────────────────
        recent = signals[-10:] if signals else []
        if recent:
            scores = [float(s.get("score", 0) or 0) for s in recent]
            avg_score = sum(scores) / len(scores)
            if avg_score < self.rules.score_drop_below:
                a = Alert(
                    rule="SCORE_DROP",
                    severity="WARNING",
                    message=(
                        f"Avg score of last {len(recent)} signals is "
                        f"{avg_score:.1f} (below threshold {self.rules.score_drop_below})"
                    ),
                    value=avg_score,
                    threshold=self.rules.score_drop_below,
                )
                fired.append(a)

        # ── Filter cooldowns and dispatch ──────────────────────────────
        now = time.monotonic()
        dispatched: List[Alert] = []
        for alert in fired:
            last = self._cooldowns.get(alert.rule, 0.0)
            if now - last >= self.rules.cooldown_seconds:
                self._cooldowns[alert.rule] = now
                dispatched.append(alert)
                self._record(alert)
                self._dispatch(alert)

        return dispatched

    # ── Internal helpers ───────────────────────────────────────────────────

    def _record(self, alert: Alert) -> None:
        with self._lock:
            self._log.append(alert)
            if len(self._log) > self.MAX_LOG_SIZE:
                self._log.pop(0)

    def _dispatch(self, alert: Alert) -> None:
        """Fire-and-forget dispatch to all sinks."""
        payload = alert.to_dict()
        log.warning(
            "Alert fired",
            rule=alert.rule,
            severity=alert.severity,
            message=alert.message,
        )

        # Telegram
        if self._telegram_fn:
            sev_emoji = {"CRITICAL": "🚨", "WARNING": "⚠️", "INFO": "ℹ️"}.get(alert.severity, "•")
            try:
                self._telegram_fn(
                    f"{sev_emoji} *ETH Signal Bot Alert*\n"
                    f"Rule: `{alert.rule}`\n"
                    f"{alert.message}"
                )
            except Exception as exc:
                log.error("Telegram alert dispatch failed", exc=str(exc))

        # Webhooks (in threads so we don't block the scan loop)
        with self._lock:
            hooks = list(self._webhooks)

        for url in hooks:
            threading.Thread(
                target=self._post_webhook,
                args=(url, payload),
                daemon=True,
            ).start()

    @staticmethod
    def _post_webhook(url: str, payload: dict) -> None:
        try:
            resp = requests.post(url, json=payload, timeout=10)
            log.info("Webhook dispatched", url=url, status=resp.status_code)
        except Exception as exc:
            log.error("Webhook dispatch failed", url=url, exc=str(exc))

    # ── Public log accessors ───────────────────────────────────────────────

    def get_log(self, limit: int = 100) -> List[dict]:
        with self._lock:
            return [a.to_dict() for a in self._log[-limit:]]

    def get_log_by_rule(self, rule: str) -> List[dict]:
        with self._lock:
            return [a.to_dict() for a in self._log if a.rule == rule]

    def get_log_by_severity(self, severity: str) -> List[dict]:
        with self._lock:
            return [a.to_dict() for a in self._log if a.severity == severity.upper()]

    def clear_log(self) -> int:
        with self._lock:
            n = len(self._log)
            self._log.clear()
            return n


# ── Module-level singleton (imported by routes and scheduler) ──────────────

    # ── v5 Power Upgrade additions ─────────────────────────────────────────

    def get_recent(self, limit: int = 10) -> list:
        """Return the most recent `limit` alerts, newest first."""
        with self._lock:
            items = list(self._log)
        return [a.to_dict() for a in reversed(items)][:limit]

    def get_stats(self) -> dict:
        """Summary stats for the admin dashboard."""
        with self._lock:
            items = list(self._log)
        total     = len(items)
        by_rule:  dict = {}
        by_sev:   dict = {}
        for a in items:
            by_rule[a.rule]     = by_rule.get(a.rule, 0) + 1
            by_sev[a.severity]  = by_sev.get(a.severity, 0) + 1
        return {
            "total":       total,
            "by_rule":     by_rule,
            "by_severity": by_sev,
            "cooldowns_active": {
                rule: round(self.rules.cooldown_seconds - (time.monotonic() - ts), 0)
                for rule, ts in self._cooldowns.items()
                if time.monotonic() - ts < self.rules.cooldown_seconds
            },
        }

    def evaluate_extended(self, state: dict) -> list:
        """
        v5 extended rule set — call AFTER evaluate() to fire additional
        higher-precision alerts without duplicating base logic.

        Additional rules:
            REGIME_CHANGE   — regime changed since last scan
            OPEN_TRADE_LIMIT — open trades >= 90% of max
            STALE_SCAN       — last scan was >10 min ago
            WIN_RATE_DROP    — rolling 10-trade WR below 40%
        """
        from datetime import datetime, timezone
        fired = []
        now   = time.monotonic()

        # ── REGIME_CHANGE ────────────────────────────────────────────────
        current_regime = state.get("regime", "")
        prev_regime    = getattr(self, "_prev_regime", current_regime)
        if current_regime and current_regime != prev_regime:
            fired.append(Alert(
                rule="REGIME_CHANGE",
                severity="INFO",
                message=f"Regime changed: {prev_regime} → {current_regime}",
                value=0.0,
                threshold=0.0,
            ))
        self._prev_regime = current_regime  # type: ignore[attr-defined]

        # ── OPEN_TRADE_LIMIT ─────────────────────────────────────────────
        port      = state.get("portfolio", {})
        open_t    = int(port.get("open_trades", 0) or 0)
        try:
            from app.config import get_config
            max_t = get_config().portfolio.max_concurrent_trades
        except Exception:
            max_t = 3
        if max_t > 0 and open_t / max_t >= 0.90:
            fired.append(Alert(
                rule="OPEN_TRADE_LIMIT",
                severity="WARNING",
                message=f"Open trades at {open_t}/{max_t} ({open_t/max_t*100:.0f}% capacity)",
                value=float(open_t),
                threshold=float(max_t) * 0.90,
            ))

        # ── STALE_SCAN ───────────────────────────────────────────────────
        last_scan_str = state.get("last_scan")
        if last_scan_str:
            try:
                last_dt = datetime.fromisoformat(str(last_scan_str))
                if not last_dt.tzinfo:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                age_min = (datetime.now(timezone.utc) - last_dt).total_seconds() / 60
                if age_min > 10:
                    fired.append(Alert(
                        rule="STALE_SCAN",
                        severity="WARNING",
                        message=f"Last scan was {age_min:.0f} min ago — scheduler may be stuck",
                        value=age_min,
                        threshold=10.0,
                    ))
            except Exception:
                pass

        # ── WIN_RATE_DROP ────────────────────────────────────────────────
        signals = state.get("recent_signals", [])
        last10  = [s for s in signals[-10:] if s.get("status") in ("WIN", "LOSS")]
        if len(last10) >= 5:
            wins    = sum(1 for s in last10 if s.get("status") == "WIN")
            wr      = wins / len(last10)
            if wr < 0.40:
                fired.append(Alert(
                    rule="WIN_RATE_DROP",
                    severity="WARNING",
                    message=f"Rolling 10-trade win rate is {wr*100:.0f}% — below 40% floor",
                    value=wr,
                    threshold=0.40,
                ))

        # ── Apply cooldowns and dispatch ─────────────────────────────────
        dispatched = []
        for alert in fired:
            last = self._cooldowns.get(alert.rule, 0.0)
            if now - last >= self.rules.cooldown_seconds:
                self._cooldowns[alert.rule] = now
                dispatched.append(alert)
                self._record(alert)
                self._dispatch(alert)
        return dispatched


alert_manager = AlertManager()
