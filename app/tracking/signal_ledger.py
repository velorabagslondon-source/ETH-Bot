"""
app/tracking/signal_ledger.py

Signal History Ledger — permanent record of every generated signal.

Design choices:
  - Primary: JSON file storage (no migration risk, works on macOS 10.13+)
  - Thread-safe via a simple file lock (no asyncio required from Flask routes)
  - Each record holds: timestamp, asset, direction, entry/target/stop,
    confidence, grade, status, pnl, reason, and explanation fields
  - Compatible with Python 3.9

Public API:
    ledger = SignalLedger()
    ledger.append(record)           # add a new signal
    ledger.update_status(sid, ...) # mark win/loss/expired + pnl
    ledger.get_all()               # list[dict], newest first
    ledger.get_closed()            # only closed signals
    ledger.get_stats()             # aggregate metrics dict
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

_LEDGER_DIR = Path(os.environ.get("DATA_DIR", "data"))
_LEDGER_FILE = _LEDGER_DIR / "signal_ledger.json"

_lock = threading.Lock()

UTC = timezone.utc


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _load_raw() -> List[dict]:
    """Load raw list from JSON file; returns [] if missing or corrupt."""
    try:
        if _LEDGER_FILE.exists():
            text = _LEDGER_FILE.read_text(encoding="utf-8")
            data = json.loads(text)
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []


def _save_raw(records: List[dict]) -> None:
    """Atomically write the ledger."""
    _LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _LEDGER_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(_LEDGER_FILE)


class SignalLedger:
    """
    Thread-safe, file-backed signal history ledger.

    All methods are safe to call from Flask routes (sync context).
    """

    def __init__(self, ledger_file: Optional[Path] = None) -> None:
        global _LEDGER_FILE
        if ledger_file:
            _LEDGER_FILE = Path(ledger_file)

    # ── Write operations ──────────────────────────────────────────────────

    def append(
        self,
        *,
        signal_id: str,
        asset: str,
        direction: str,           # LONG / SHORT / NEUTRAL
        entry_price: float,
        target_price: float,
        stop_loss: float,
        confidence: float,        # 0-100
        grade: str,               # A+, A, B, C
        reason: str,
        volatility_reason: str = "",
        regime_reason: str = "",
        risk_warning: str = "",
        strategy: str = "",
        instrument: str = "",
        eth_spot: float = 0.0,
    ) -> dict:
        """Append a new OPEN signal to the ledger. Returns the record."""
        record: dict = {
            "signal_id": signal_id,
            "timestamp": _now_iso(),
            "asset": asset,
            "direction": direction,
            "entry_price": entry_price,
            "target_price": target_price,
            "stop_loss": stop_loss,
            "confidence": round(confidence, 1),
            "grade": grade,
            "status": "open",        # open | win | loss | expired
            "pnl": None,
            "pnl_pct": None,
            "closed_at": None,
            "reason": reason,
            "volatility_reason": volatility_reason,
            "regime_reason": regime_reason,
            "risk_warning": risk_warning,
            "strategy": strategy,
            "instrument": instrument,
            "eth_spot_at_entry": eth_spot,
        }
        with _lock:
            records = _load_raw()
            records.append(record)
            _save_raw(records)
        return record

    def update_status(
        self,
        signal_id: str,
        status: str,             # win | loss | expired
        pnl: Optional[float] = None,
        pnl_pct: Optional[float] = None,
    ) -> bool:
        """Update an existing signal's status and PnL. Returns True if found."""
        found = False
        with _lock:
            records = _load_raw()
            for rec in records:
                if rec.get("signal_id") == signal_id:
                    rec["status"] = status
                    rec["pnl"] = pnl
                    rec["pnl_pct"] = pnl_pct
                    rec["closed_at"] = _now_iso()
                    found = True
                    break
            if found:
                _save_raw(records)
        return found

    # ── Read operations ───────────────────────────────────────────────────

    def get_all(self, limit: int = 200) -> List[dict]:
        """Return all signals, newest first."""
        with _lock:
            records = _load_raw()
        records.sort(key=lambda r: r.get("timestamp", ""), reverse=True)
        return records[:limit]

    def get_recent(self, limit: int = 50) -> List[dict]:
        return self.get_all(limit=limit)

    def get_closed(self) -> List[dict]:
        """Return only closed (win/loss/expired) signals, newest first."""
        all_records = self.get_all(limit=10000)
        return [r for r in all_records if r.get("status") in ("win", "loss", "expired")]

    def get_open(self) -> List[dict]:
        all_records = self.get_all(limit=10000)
        return [r for r in all_records if r.get("status") == "open"]

    def get_stats(self) -> dict:
        """
        Compute aggregate performance metrics.
        Returns safe defaults when ledger is empty.
        """
        all_records = self.get_all(limit=10000)
        total = len(all_records)
        closed = [r for r in all_records if r.get("status") in ("win", "loss", "expired")]
        wins = [r for r in closed if r.get("status") == "win"]
        losses = [r for r in closed if r.get("status") == "loss"]

        win_rate = (len(wins) / len(closed) * 100) if closed else 0.0

        pnls = [r["pnl"] for r in closed if r.get("pnl") is not None]
        total_pnl = sum(pnls)

        # ROI% — sum of pnl_pct for closed trades
        pnl_pcts = [r["pnl_pct"] for r in closed if r.get("pnl_pct") is not None]
        avg_roi = (sum(pnl_pcts) / len(pnl_pcts)) if pnl_pcts else 0.0

        # Max drawdown (worst consecutive loss run)
        max_drawdown = _calc_max_drawdown(pnls)

        # Best grade achieved
        grade_order = {"A+": 0, "A": 1, "B": 2, "C": 3}
        grades = [r.get("grade", "C") for r in all_records]
        best_grade = min(grades, key=lambda g: grade_order.get(g, 99)) if grades else "—"

        # Equity curve: running sum of PnL over closed trades (chronological)
        closed_chron = sorted(closed, key=lambda r: r.get("timestamp", ""))
        equity = []
        running = 0.0
        for r in closed_chron:
            running += r.get("pnl") or 0.0
            equity.append({
                "t": r.get("closed_at") or r.get("timestamp"),
                "v": round(running, 2),
            })

        return {
            "total_signals": total,
            "total_closed": len(closed),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(win_rate, 1),
            "total_pnl": round(total_pnl, 2),
            "avg_roi_pct": round(avg_roi, 2),
            "max_drawdown": round(max_drawdown, 2),
            "best_grade": best_grade,
            "equity_curve": equity,
        }


def _calc_max_drawdown(pnls: List[float]) -> float:
    """Calculate max drawdown from a sequential list of PnL values."""
    if not pnls:
        return 0.0
    peak = 0.0
    max_dd = 0.0
    running = 0.0
    for p in pnls:
        running += p
        if running > peak:
            peak = running
        dd = peak - running
        if dd > max_dd:
            max_dd = dd
    return max_dd


# Module-level singleton
_ledger_instance: Optional[SignalLedger] = None


def get_ledger() -> SignalLedger:
    global _ledger_instance
    if _ledger_instance is None:
        _ledger_instance = SignalLedger()
    return _ledger_instance
