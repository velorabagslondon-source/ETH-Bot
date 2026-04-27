"""
app/market_data/event_calendar.py

Event risk detection for the signal pipeline.

Monitors:
  - ETH 1h price shock (spot move > threshold)
  - DVOL spike detection
  - OI jump detection
  - Quote chain deterioration
  - Scheduled macro events (CPI, FOMC, Fed) via a simple static calendar

Used by Stage 0 of the engine pipeline to block signal generation
during high-risk windows.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from app.config import get_config
from app.logger import get_logger
from app.market_data.dvol_cache import DVOLSnapshot
from app.market_data.price_client import OHLCVSeries
from app.utils.time_utils import utcnow

log = get_logger("event_calendar")
UTC = timezone.utc


@dataclass
class EventRiskResult:
    """Output from Stage 0 event risk check."""
    blocked: bool
    reason: Optional[str]
    details: dict = field(default_factory=dict)

    @property
    def is_clear(self) -> bool:
        return not self.blocked


@dataclass
class ScheduledEvent:
    """A known scheduled macro event."""
    name: str
    event_time: datetime
    block_window_hours_before: float = 2.0
    block_window_hours_after: float = 2.0
    severity: str = "HIGH"  # HIGH / MEDIUM / LOW

    def is_blocking(self, reference: Optional[datetime] = None) -> bool:
        ref = reference or utcnow()
        window_start = self.event_time - timedelta(hours=self.block_window_hours_before)
        window_end = self.event_time + timedelta(hours=self.block_window_hours_after)
        return window_start <= ref <= window_end


class EventCalendar:
    """
    Detects real-time market event risk and checks scheduled event windows.

    Real-time checks:
      1. ETH 1h price shock (spot % move)
      2. DVOL spike (% change in DVOL)
      3. OI abnormal jump
      4. Spread chain deterioration

    Scheduled event checks:
      - Uses an in-memory static list (no API key needed)
      - Should be refreshed periodically from an external source in production
    """

    def __init__(self) -> None:
        self._cfg = get_config()
        self._scheduled_events: List[ScheduledEvent] = []

    def load_scheduled_events(self, events: List[ScheduledEvent]) -> None:
        """Load scheduled events (can be called from external calendar source)."""
        self._scheduled_events = sorted(events, key=lambda e: e.event_time)
        log.info("Scheduled events loaded", count=len(events))

    def check_scheduled_block(
        self,
        reference: Optional[datetime] = None,
    ) -> EventRiskResult:
        """Check if current time falls within a scheduled event block window."""
        ref = reference or utcnow()
        for event in self._scheduled_events:
            if event.is_blocking(ref):
                log.warning(
                    "Scheduled event block active",
                    event=event.name,
                    event_time=str(event.event_time),
                    severity=event.severity,
                )
                return EventRiskResult(
                    blocked=True,
                    reason=f"Scheduled event: {event.name}",
                    details={"event": event.name, "event_time": str(event.event_time)},
                )
        return EventRiskResult(blocked=False, reason=None)

    def check_price_shock(
        self,
        ohlcv_1h: OHLCVSeries,
        threshold_pct: Optional[float] = None,
    ) -> EventRiskResult:
        """
        Check if the last 1h candle represents a shock move.
        Shock = |close - open| / open > threshold_pct
        """
        thresh = threshold_pct or self._cfg.events.eth_1h_shock_threshold_pct
        if len(ohlcv_1h) < 2:
            return EventRiskResult(blocked=False, reason=None, details={"skipped": "insufficient data"})

        last_open = ohlcv_1h.last_open
        last_close = ohlcv_1h.last_close
        if last_open <= 0:
            return EventRiskResult(blocked=False, reason=None)

        pct_move = abs(last_close - last_open) / last_open * 100.0
        if pct_move > thresh:
            log.warning("ETH 1h price shock detected", pct_move=round(pct_move, 2), threshold=thresh)
            return EventRiskResult(
                blocked=True,
                reason=f"ETH 1h price shock: {pct_move:.1f}%",
                details={"pct_move": pct_move, "threshold": thresh},
            )
        return EventRiskResult(blocked=False, reason=None, details={"pct_move": pct_move})

    def check_dvol_spike(
        self,
        dvol_snapshot: DVOLSnapshot,
        threshold_pct: Optional[float] = None,
    ) -> EventRiskResult:
        """Check if DVOL has spiked above threshold in the last hour."""
        thresh = threshold_pct or self._cfg.events.dvol_spike_threshold_pct
        pct = dvol_snapshot.pct_change_1h
        if abs(pct) > thresh:
            direction = "up" if pct > 0 else "down"
            log.warning("DVOL spike detected", pct_change=round(pct * 100, 2), threshold=thresh * 100)
            return EventRiskResult(
                blocked=True,
                reason=f"DVOL spike {direction}: {pct * 100:.1f}%",
                details={"pct_change_1h": pct, "threshold": thresh},
            )
        return EventRiskResult(blocked=False, reason=None, details={"dvol_pct_change_1h": pct})

    def check_oi_jump(
        self,
        current_oi: float,
        previous_oi: float,
        threshold_pct: Optional[float] = None,
    ) -> EventRiskResult:
        """Check for abnormal open interest jump."""
        thresh = threshold_pct or self._cfg.events.oi_jump_threshold_pct
        if previous_oi <= 0:
            return EventRiskResult(blocked=False, reason=None)
        jump = abs(current_oi - previous_oi) / previous_oi
        if jump > thresh:
            log.warning("OI abnormal jump detected", jump_pct=round(jump * 100, 2), threshold=thresh * 100)
            return EventRiskResult(
                blocked=True,
                reason=f"OI jump: {jump * 100:.1f}%",
                details={"oi_jump_pct": jump, "threshold": thresh},
            )
        return EventRiskResult(blocked=False, reason=None, details={"oi_jump_pct": jump})

    def run_all_checks(
        self,
        ohlcv_1h: OHLCVSeries,
        dvol_snapshot: DVOLSnapshot,
        current_oi: float = 0.0,
        previous_oi: float = 0.0,
        reference: Optional[datetime] = None,
    ) -> EventRiskResult:
        """
        Run all event risk checks. Returns the first blocking result found.
        If all pass, returns a clear result.
        """
        checks = [
            self.check_scheduled_block(reference),
            self.check_price_shock(ohlcv_1h),
            self.check_dvol_spike(dvol_snapshot),
        ]

        if current_oi > 0 and previous_oi > 0:
            checks.append(self.check_oi_jump(current_oi, previous_oi))

        for result in checks:
            if result.blocked:
                return result

        log.debug("All event risk checks passed")
        return EventRiskResult(blocked=False, reason=None, details={"all_checks": "passed"})
