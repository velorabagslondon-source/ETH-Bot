"""
app/alerts/watchlist.py

Feature 19 — Instrument Watchlist Manager
==========================================

Allows users to pin specific ETH options instruments (or parameter
combinations) to a watchlist that is continuously evaluated against
the live dashboard state.  Watch items can fire one-shot or repeating
alerts when their condition triggers.

Endpoints (registered in routes.py):
    GET    /api/watchlist               — list all watch items
    POST   /api/watchlist               — add a watch item
    DELETE /api/watchlist/<watch_id>    — remove a watch item
    GET    /api/watchlist/triggered     — items that have already fired

Watch item schema (POST body):
    {
      "label":          "Big Call Strike",       # required, human name
      "instrument":     "ETH-28MAR25-3000-C",    # optional instrument filter
      "grade_min":      "A",                     # "A+" | "A" | "B" | any
      "score_min":      65.0,
      "dvol_rank_min":  55.0,
      "bias":           "BULLISH",               # or null for any
      "one_shot":       true                     # true = fire once then disable
    }

Triggered item shape (in GET /api/watchlist/triggered):
    {
      "watch_id": "…",
      "label":    "…",
      "signal":   { …matching signal… },
      "fired_at": "…"
    }

Usage:
    from app.alerts.watchlist import WatchlistManager
    wl = WatchlistManager()
    wl.evaluate(state["recent_signals"])    # call after each scan
"""
from __future__ import annotations

import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.logger import get_logger

log = get_logger("watchlist")
UTC = timezone.utc

_GRADE_RANK: Dict[str, int] = {"A+": 4, "A": 3, "B": 2, "FAIL": 1, "—": 0}


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


def _grade_gte(signal_grade: str, min_grade: str) -> bool:
    """Return True if signal_grade >= min_grade in rank order."""
    return _GRADE_RANK.get(signal_grade.upper(), 0) >= _GRADE_RANK.get(min_grade.upper(), 0)


class WatchItem:
    """Represents a single watch condition."""

    def __init__(self, data: dict) -> None:
        self.watch_id:       str            = str(uuid.uuid4())[:8]
        self.label:          str            = str(data.get("label") or "Unnamed Watch")
        self.instrument:     Optional[str]  = data.get("instrument")
        self.grade_min:      str            = str(data.get("grade_min") or "B").upper()
        self.score_min:      float          = _safe_float(data.get("score_min"), 0.0)
        self.dvol_rank_min:  float          = _safe_float(data.get("dvol_rank_min"), 0.0)
        self.bias:           Optional[str]  = (
            data.get("bias", "").upper() or None
        )
        self.one_shot:       bool           = bool(data.get("one_shot", True))
        self.enabled:        bool           = True
        self.created_at:     str            = datetime.now(UTC).isoformat()
        self.triggered_count: int           = 0

    def matches(self, signal: dict) -> bool:
        """Return True if signal satisfies all conditions of this watch item."""
        if not self.enabled:
            return False

        grade    = str(signal.get("grade")   or "FAIL").upper()
        score    = _safe_float(signal.get("score"), 0.0)
        dvol_r   = _safe_float(signal.get("dvol_rank_30d"), 0.0)
        bias     = str(signal.get("bias")    or "").upper()
        instr    = str(signal.get("instrument_name") or "")

        if self.instrument and self.instrument.upper() not in instr.upper():
            return False
        if not _grade_gte(grade, self.grade_min):
            return False
        if score < self.score_min:
            return False
        if dvol_r < self.dvol_rank_min:
            return False
        if self.bias and bias != self.bias:
            return False

        return True

    def to_dict(self) -> dict:
        return {
            "watch_id":        self.watch_id,
            "label":           self.label,
            "instrument":      self.instrument,
            "grade_min":       self.grade_min,
            "score_min":       self.score_min,
            "dvol_rank_min":   self.dvol_rank_min,
            "bias":            self.bias,
            "one_shot":        self.one_shot,
            "enabled":         self.enabled,
            "triggered_count": self.triggered_count,
            "created_at":      self.created_at,
        }


class WatchlistManager:
    """Thread-safe manager for watchlist items and trigger history."""

    _MAX_TRIGGERED = 200    # rolling cap on trigger log
    _MAX_ITEMS     = 50     # max watchlist size

    def __init__(self) -> None:
        self._lock:      threading.Lock      = threading.Lock()
        self._items:     Dict[str, WatchItem] = {}
        self._triggered: List[dict]           = []

    # ── CRUD ────────────────────────────────────────────────────────────────

    def add(self, data: dict) -> dict:
        """Add a new watch item. Returns the created item dict."""
        with self._lock:
            if len(self._items) >= self._MAX_ITEMS:
                raise ValueError(f"Watchlist full (max {self._MAX_ITEMS} items)")
            item = WatchItem(data)
            self._items[item.watch_id] = item
            log.info("Watchlist item added", watch_id=item.watch_id, label=item.label)
            return item.to_dict()

    def remove(self, watch_id: str) -> bool:
        """Remove a watch item by ID. Returns True if found."""
        with self._lock:
            if watch_id in self._items:
                del self._items[watch_id]
                log.info("Watchlist item removed", watch_id=watch_id)
                return True
            return False

    def list_items(self) -> List[dict]:
        with self._lock:
            return [item.to_dict() for item in self._items.values()]

    def list_triggered(self) -> List[dict]:
        with self._lock:
            return list(self._triggered)

    # ── Evaluation ──────────────────────────────────────────────────────────

    def evaluate(self, signals: List[dict]) -> List[dict]:
        """
        Evaluate all signals against all active watch items.
        Returns list of newly fired trigger events.

        Call this after each scan cycle.
        """
        fired: List[dict] = []
        with self._lock:
            for item in list(self._items.values()):
                if not item.enabled:
                    continue
                for sig in signals:
                    if item.matches(sig):
                        event = {
                            "watch_id":   item.watch_id,
                            "label":      item.label,
                            "signal_id":  sig.get("signal_id"),
                            "instrument": sig.get("instrument_name"),
                            "grade":      sig.get("grade"),
                            "score":      sig.get("score"),
                            "fired_at":   datetime.now(UTC).isoformat(),
                        }
                        fired.append(event)
                        self._triggered.append(event)
                        item.triggered_count += 1

                        if item.one_shot:
                            item.enabled = False
                            break   # only fire once per evaluation for one-shot

                # Trim trigger log
                if len(self._triggered) > self._MAX_TRIGGERED:
                    self._triggered = self._triggered[-self._MAX_TRIGGERED:]

        if fired:
            log.info("Watchlist triggers fired", count=len(fired))
        return fired

    def stats(self) -> dict:
        with self._lock:
            active   = sum(1 for i in self._items.values() if i.enabled)
            disabled = len(self._items) - active
            return {
                "total_items":    len(self._items),
                "active":         active,
                "disabled":       disabled,
                "total_triggered": len(self._triggered),
            }
