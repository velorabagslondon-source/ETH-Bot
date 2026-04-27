"""
app/engine/regime_tracker.py

v5 Power Upgrade — Regime Transition Tracker
=============================================

Logs every regime change detected across scans and exposes:
  • A ring-buffer of the last 200 transitions with timestamps
  • The current regime and how long it has been active
  • Alignment score delta between consecutive scans
  • GET /api/regime/transitions  — full transition log
  • GET /api/regime/current      — live regime card with duration

A "transition" is defined as ANY change in the 1-field tuple
(regime_label, dominant_bias, recommended_mode) between two
consecutive scans.

Usage (called from scheduler.py after every scan):
    from app.engine.regime_tracker import RegimeTracker
    tracker = RegimeTracker()
    tracker.record(multi_tf_result, dashboard_state)

Thread-safe: uses threading.Lock for all list mutations.
"""
from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from app.logger import get_logger

log = get_logger("regime_tracker")
UTC = timezone.utc

_MAX_HISTORY = 200


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _safe(val: Any, default: Any = None) -> Any:
    return val if val is not None else default


class RegimeTransition:
    """Snapshot of one regime state, plus delta info from previous."""

    __slots__ = (
        "from_regime", "to_regime",
        "from_bias", "to_bias",
        "from_mode", "to_mode",
        "alignment_score_before", "alignment_score_after",
        "eth_spot", "dvol_rank",
        "timestamp",
    )

    def __init__(self, prev: Optional[dict], current: dict, state: dict) -> None:
        self.from_regime  = _safe(prev.get("overall_regime") if prev else None, "—")
        self.to_regime    = _safe(current.get("overall_regime"), "UNKNOWN")
        self.from_bias    = _safe(prev.get("dominant_bias") if prev else None, "—")
        self.to_bias      = _safe(current.get("dominant_bias"), "NEUTRAL")
        self.from_mode    = _safe(prev.get("recommended_mode") if prev else None, "—")
        self.to_mode      = _safe(current.get("recommended_mode"), "NORMAL")
        self.alignment_score_before = float(prev.get("alignment_score", 0.0)) if prev else 0.0
        self.alignment_score_after  = float(_safe(current.get("alignment_score"), 0.0))
        self.eth_spot  = float(_safe(state.get("eth_spot"), 0.0))
        self.dvol_rank = float(_safe(state.get("dvol_rank"), 0.0))
        self.timestamp = _now_iso()

    def to_dict(self) -> dict:
        return {
            "from_regime":  self.from_regime,
            "to_regime":    self.to_regime,
            "from_bias":    self.from_bias,
            "to_bias":      self.to_bias,
            "from_mode":    self.from_mode,
            "to_mode":      self.to_mode,
            "alignment_before": round(self.alignment_score_before, 3),
            "alignment_after":  round(self.alignment_score_after, 3),
            "alignment_delta":  round(self.alignment_score_after - self.alignment_score_before, 3),
            "eth_spot":     round(self.eth_spot, 2),
            "dvol_rank":    round(self.dvol_rank, 1),
            "timestamp":    self.timestamp,
        }

    def is_significant(self) -> bool:
        """True if regime, bias, OR mode actually changed (not just alignment drift)."""
        return (
            self.from_regime != self.to_regime
            or self.from_bias != self.to_bias
            or self.from_mode != self.to_mode
        )


class RegimeTracker:
    """
    Singleton-friendly tracker.  Instantiate once in routes.py / scheduler.
    Call record() after every multi-TF regime analysis.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._history: deque = deque(maxlen=_MAX_HISTORY)   # RegimeTransition objects
        self._prev_snapshot: Optional[dict] = None
        self._current_since: Optional[str] = None            # ISO timestamp when regime entered
        self._current_regime: str = "UNKNOWN"
        self._scan_count: int = 0

    # ── Public API ─────────────────────────────────────────────────────────

    def record(self, multi_tf_result: dict, dashboard_state: dict) -> Optional[RegimeTransition]:
        """
        Called from scheduler after every scan.

        multi_tf_result should be the dict returned by MultiTFRegime.analyze().
        Returns the RegimeTransition if a significant change occurred, else None.
        """
        with self._lock:
            self._scan_count += 1
            transition = RegimeTransition(self._prev_snapshot, multi_tf_result, dashboard_state)

            changed = transition.is_significant()

            if changed:
                self._history.append(transition)
                self._current_regime = transition.to_regime
                self._current_since = transition.timestamp
                log.info(
                    "Regime transition",
                    from_regime=transition.from_regime,
                    to_regime=transition.to_regime,
                    from_mode=transition.from_mode,
                    to_mode=transition.to_mode,
                )
            elif not self._current_since:
                # First scan — initialise without logging a transition
                self._current_regime = transition.to_regime
                self._current_since = _now_iso()

            self._prev_snapshot = multi_tf_result
            return transition if changed else None

    def get_transitions(self, limit: int = 50) -> List[dict]:
        """Return the most recent `limit` transitions, newest first."""
        with self._lock:
            items = list(self._history)
        return [t.to_dict() for t in reversed(items)][:limit]

    def get_current(self) -> dict:
        """
        Return current regime card.

        duration_minutes — how long the current regime has been active.
        """
        with self._lock:
            regime  = self._current_regime
            since   = self._current_since
            scans   = self._scan_count
            prev    = self._prev_snapshot or {}

        duration_min: Optional[float] = None
        if since:
            try:
                dt = datetime.fromisoformat(since)
                duration_min = (datetime.now(UTC) - dt).total_seconds() / 60
            except ValueError:
                pass

        return {
            "regime":           regime,
            "dominant_bias":    prev.get("dominant_bias", "NEUTRAL"),
            "recommended_mode": prev.get("recommended_mode", "NORMAL"),
            "alignment_score":  prev.get("alignment_score", 0.0),
            "overall_alignment":prev.get("overall_alignment", "UNKNOWN"),
            "active_since":     since,
            "duration_minutes": round(duration_min, 1) if duration_min is not None else None,
            "total_scans":      scans,
            "transitions_logged": self._get_transition_count(),
        }

    def get_summary_stats(self) -> dict:
        """Aggregated stats over the full history."""
        with self._lock:
            items = list(self._history)

        if not items:
            return {"total_transitions": 0}

        regime_counts: Dict[str, int] = {}
        mode_counts:   Dict[str, int] = {}
        for t in items:
            regime_counts[t.to_regime] = regime_counts.get(t.to_regime, 0) + 1
            mode_counts[t.to_mode]     = mode_counts.get(t.to_mode, 0) + 1

        most_common_regime = max(regime_counts, key=regime_counts.get)
        most_common_mode   = max(mode_counts,   key=mode_counts.get)

        return {
            "total_transitions": len(items),
            "regime_counts":     regime_counts,
            "mode_counts":       mode_counts,
            "most_common_regime": most_common_regime,
            "most_common_mode":   most_common_mode,
            "oldest_recorded":   items[0].timestamp if items else None,
            "newest_recorded":   items[-1].timestamp if items else None,
        }

    # ── Telegram summary ───────────────────────────────────────────────────

    def format_telegram(self) -> str:
        """Return a compact Telegram-ready text block."""
        current = self.get_current()
        stats   = self.get_summary_stats()

        regime   = current.get("regime", "UNKNOWN")
        bias     = current.get("dominant_bias", "NEUTRAL")
        mode     = current.get("recommended_mode", "NORMAL")
        align    = current.get("overall_alignment", "—")
        score    = current.get("alignment_score", 0.0)
        dur      = current.get("duration_minutes")
        total_t  = stats.get("total_transitions", 0)

        regime_emoji = {"EXTREME_VOL": "🔥", "HIGH_VOL": "⚡", "NORMAL": "🟢", "LOW_VOL": "💤"}.get(regime, "🔵")
        mode_emoji   = {"AGGRESSIVE": "🚀", "NORMAL": "🟢", "CONSERVATIVE": "🛡️", "PAUSE": "⏸️"}.get(mode, "🔵")
        bias_emoji   = {"BULLISH": "📈", "BEARISH": "📉", "NEUTRAL": "➡️"}.get(bias, "➡️")
        align_emoji  = "✅" if align == "ALIGNED" else "⚠️"

        dur_str = f"{dur:.0f}m" if dur is not None else "—"

        lines = [
            "🌐 *Multi-TF Regime Status*",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"{regime_emoji} Regime:    `{regime}`",
            f"{bias_emoji} Bias:      `{bias}`",
            f"{mode_emoji} Mode:      `{mode}`",
            f"{align_emoji} Alignment: `{align}` ({score:.0%})",
            f"⏱ Active for: {dur_str}",
            f"🔀 Transitions logged: {total_t}",
        ]

        recent = self.get_transitions(limit=3)
        if recent:
            lines.append("")
            lines.append("🕒 *Recent changes:*")
            for t in recent:
                ts = t["timestamp"][:16]
                lines.append(f"  `{ts}` {t['from_regime']} → {t['to_regime']}  ({t['from_mode']} → {t['to_mode']})")

        return "\n".join(lines)

    # ── Private ────────────────────────────────────────────────────────────

    def _get_transition_count(self) -> int:
        return len(self._history)


# Module-level singleton — import and use directly
_tracker: Optional[RegimeTracker] = None


def get_regime_tracker() -> RegimeTracker:
    global _tracker
    if _tracker is None:
        _tracker = RegimeTracker()
    return _tracker
