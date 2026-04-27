"""
app/ai/ai_memory.py

AI Memory & Context Manager.

Maintains a rolling context window of:
  - Recent signals (last 20) with outcomes
  - Market regime history (last 10 scans)
  - Portfolio snapshots (last 5)
  - Conversation history per Telegram user (last 20 turns)
  - Daily performance metrics

The AI uses this memory to provide contextually aware responses,
reference past signals, and track its own prediction accuracy.

Stored at: ~/.eth_signal_bot/ai_memory.json
"""
from __future__ import annotations

import json
import threading
from collections import deque, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

MEMORY_FILE = Path.home() / ".eth_signal_bot" / "ai_memory.json"
MAX_SIGNALS     = 20
MAX_REGIMES     = 15
MAX_CONV_TURNS  = 30   # per user
MAX_PORTFOLIOS  = 8
MAX_BRIEFINGS   = 5


@dataclass
class MemorySignal:
    signal_id:   str
    instrument:  str
    grade:       str
    score:       float
    strategy:    str
    bias:        str
    regime:      str
    eth_spot:    float
    entry_price: float
    ai_confidence: Optional[float]
    outcome:     Optional[str]   # WIN / LOSS / OPEN / EXPIRED
    pnl_pct:     Optional[float]
    generated_at: str


@dataclass
class MemoryRegime:
    timestamp:  str
    bias:       str
    regime:     str
    vol_regime: str
    eth_spot:   float
    dvol_rank:  float
    signals_issued: int


@dataclass
class ConvTurn:
    role:    str   # user / assistant
    content: str
    ts:      str = field(default_factory=lambda: datetime.utcnow().isoformat())


class AIMemory:
    """
    Thread-safe persistent AI memory store.
    All public methods are safe to call from both sync and async contexts.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._signals:    Deque[MemorySignal]             = deque(maxlen=MAX_SIGNALS)
        self._regimes:    Deque[MemoryRegime]             = deque(maxlen=MAX_REGIMES)
        self._portfolios: Deque[Dict[str, Any]]           = deque(maxlen=MAX_PORTFOLIOS)
        self._briefings:  Deque[Dict[str, str]]           = deque(maxlen=MAX_BRIEFINGS)
        self._convs:      Dict[str, Deque[ConvTurn]]      = defaultdict(lambda: deque(maxlen=MAX_CONV_TURNS))
        self._daily_stats: Dict[str, Any]                 = {}
        self._load()

    # ── Persistence ────────────────────────────────────────────────────────

    def _load(self) -> None:
        if not MEMORY_FILE.exists():
            return
        try:
            data = json.loads(MEMORY_FILE.read_text())
            for s in data.get("signals", []):
                self._signals.append(MemorySignal(**s))
            for r in data.get("regimes", []):
                self._regimes.append(MemoryRegime(**r))
            for p in data.get("portfolios", []):
                self._portfolios.append(p)
            for b in data.get("briefings", []):
                self._briefings.append(b)
            for uid, turns in data.get("conversations", {}).items():
                self._convs[uid] = deque(
                    [ConvTurn(**t) for t in turns], maxlen=MAX_CONV_TURNS
                )
            self._daily_stats = data.get("daily_stats", {})
        except Exception:
            pass  # Start fresh on corrupt file

    def _save(self) -> None:
        MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        try:
            MEMORY_FILE.write_text(json.dumps({
                "signals":       [asdict(s) for s in self._signals],
                "regimes":       [asdict(r) for r in self._regimes],
                "portfolios":    list(self._portfolios),
                "briefings":     list(self._briefings),
                "conversations": {
                    uid: [asdict(t) for t in turns]
                    for uid, turns in self._convs.items()
                },
                "daily_stats":   self._daily_stats,
            }, indent=2))
        except Exception:
            pass

    # ── Signal Memory ──────────────────────────────────────────────────────

    def add_signal(
        self,
        signal_id: str,
        instrument: str,
        grade: str,
        score: float,
        strategy: str,
        bias: str,
        regime: str,
        eth_spot: float,
        entry_price: float,
        ai_confidence: Optional[float] = None,
    ) -> None:
        with self._lock:
            self._signals.append(MemorySignal(
                signal_id    = signal_id,
                instrument   = instrument,
                grade        = grade,
                score        = score,
                strategy     = strategy,
                bias         = bias,
                regime       = regime,
                eth_spot     = eth_spot,
                entry_price  = entry_price,
                ai_confidence = ai_confidence,
                outcome      = None,
                pnl_pct      = None,
                generated_at = datetime.utcnow().isoformat(),
            ))
            self._save()

    def update_signal_outcome(self, signal_id: str, outcome: str, pnl_pct: float) -> None:
        with self._lock:
            for s in self._signals:
                if s.signal_id == signal_id:
                    s.outcome  = outcome
                    s.pnl_pct  = pnl_pct
                    break
            self._save()

    def get_recent_signals(self, n: int = 10) -> List[MemorySignal]:
        with self._lock:
            return list(self._signals)[-n:]

    # ── Regime Memory ──────────────────────────────────────────────────────

    def add_regime(
        self,
        bias: str,
        regime: str,
        vol_regime: str,
        eth_spot: float,
        dvol_rank: float,
        signals_issued: int = 0,
    ) -> None:
        with self._lock:
            self._regimes.append(MemoryRegime(
                timestamp       = datetime.utcnow().isoformat(),
                bias            = bias,
                regime          = regime,
                vol_regime      = vol_regime,
                eth_spot        = eth_spot,
                dvol_rank       = dvol_rank,
                signals_issued  = signals_issued,
            ))
            self._save()

    def get_regime_history(self, n: int = 8) -> List[MemoryRegime]:
        with self._lock:
            return list(self._regimes)[-n:]

    # ── Portfolio Memory ───────────────────────────────────────────────────

    def add_portfolio_snapshot(self, snapshot: Dict[str, Any]) -> None:
        with self._lock:
            snap = dict(snapshot)
            snap["_ts"] = datetime.utcnow().isoformat()
            self._portfolios.append(snap)
            self._save()

    def latest_portfolio(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._portfolios[-1] if self._portfolios else None

    # ── Conversation Memory ────────────────────────────────────────────────

    def add_conv_turn(self, user_id: str, role: str, content: str) -> None:
        with self._lock:
            self._convs[user_id].append(ConvTurn(role=role, content=content))
            self._save()

    def get_conv_history(self, user_id: str, n: int = 10) -> List[ConvTurn]:
        with self._lock:
            return list(self._convs[user_id])[-n:]

    def clear_conv(self, user_id: str) -> None:
        with self._lock:
            self._convs[user_id].clear()
            self._save()

    # ── Briefings ──────────────────────────────────────────────────────────

    def add_briefing(self, text: str, provider: str) -> None:
        with self._lock:
            self._briefings.append({
                "text":     text,
                "provider": provider,
                "date":     datetime.utcnow().strftime("%Y-%m-%d"),
                "ts":       datetime.utcnow().isoformat(),
            })
            self._save()

    def latest_briefing(self) -> Optional[Dict[str, str]]:
        with self._lock:
            return self._briefings[-1] if self._briefings else None

    def today_briefing(self) -> Optional[Dict[str, str]]:
        """Return today's briefing if it exists."""
        today = datetime.utcnow().strftime("%Y-%m-%d")
        with self._lock:
            for b in reversed(self._briefings):
                if b.get("date") == today:
                    return b
        return None

    # ── Context Builder ────────────────────────────────────────────────────

    def build_context_block(self) -> str:
        """
        Build a concise memory context string to prepend to AI prompts.
        Gives the AI situational awareness of recent bot activity.
        """
        lines = ["=== BOT MEMORY CONTEXT ==="]

        signals = self.get_recent_signals(8)
        if signals:
            lines.append("\nRECENT SIGNALS (newest first):")
            for s in reversed(signals):
                outcome = f" → {s.outcome}({s.pnl_pct:+.1f}%)" if s.outcome else " → OPEN"
                ai_conf = f" AI:{s.ai_confidence:.0f}" if s.ai_confidence else ""
                lines.append(
                    f"  {s.signal_id} {s.instrument} {s.grade} score={s.score:.0f}{ai_conf}"
                    f" {s.strategy} bias={s.bias}{outcome}"
                )

        regimes = self.get_regime_history(4)
        if regimes:
            lines.append("\nRECENT REGIME HISTORY:")
            for r in reversed(regimes):
                lines.append(
                    f"  {r.timestamp[:16]} ETH=${r.eth_spot:.0f} "
                    f"{r.bias}/{r.regime}/{r.vol_regime} DVOL={r.dvol_rank:.0f}p"
                )

        portfolio = self.latest_portfolio()
        if portfolio:
            lines.append("\nLATEST PORTFOLIO SNAPSHOT:")
            lines.append(
                f"  Open: {portfolio.get('open_trades',0)} trades | "
                f"PnL: {portfolio.get('total_pnl_pct',0):+.1f}% | "
                f"Win rate: {portfolio.get('win_rate',0):.0f}%"
            )

        lines.append("=== END CONTEXT ===\n")
        return "\n".join(lines)

    # ── Stats ──────────────────────────────────────────────────────────────

    def signal_stats(self) -> Dict[str, Any]:
        with self._lock:
            sigs = list(self._signals)
            closed = [s for s in sigs if s.outcome in ("WIN", "LOSS")]
            wins   = [s for s in closed if s.outcome == "WIN"]
            return {
                "total":    len(sigs),
                "open":     len([s for s in sigs if not s.outcome]),
                "closed":   len(closed),
                "win_rate": len(wins) / len(closed) * 100 if closed else 0,
                "avg_ai_confidence": (
                    sum(s.ai_confidence for s in sigs if s.ai_confidence) /
                    max(1, len([s for s in sigs if s.ai_confidence]))
                ),
            }


# ── Singleton ──────────────────────────────────────────────────────────────

_memory: Optional[AIMemory] = None


def get_memory() -> AIMemory:
    global _memory
    if _memory is None:
        _memory = AIMemory()
    return _memory
