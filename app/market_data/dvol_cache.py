"""
app/market_data/dvol_cache.py

DVOL (Deribit Volatility Index) cache and percentile rank computation.

Provides:
  - Fetch and cache recent DVOL history
  - Compute 30-day and 90-day DVOL rank (percentile position)
  - Compute realized volatility
  - Detect DVOL spikes for event risk
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

import numpy as np

from app.deribit.client import DeribitClient
from app.deribit.models import DeribitHistoricalVolatility
from app.logger import get_logger
from app.utils.math_utils import close_to_close_volatility, parkinson_volatility, percentile_rank
from app.utils.time_utils import utcnow

log = get_logger("dvol_cache")
UTC = timezone.utc


class DVOLSnapshot:
    """Current DVOL state including rank metrics."""

    def __init__(
        self,
        current: float,
        rank_30d: float,
        rank_90d: float,
        pct_change_1h: float,
        pct_change_24h: float,
        history_30d: List[float],
        history_90d: List[float],
        fetched_at: datetime,
    ) -> None:
        self.current = current
        self.rank_30d = rank_30d
        self.rank_90d = rank_90d
        self.pct_change_1h = pct_change_1h
        self.pct_change_24h = pct_change_24h
        self.history_30d = history_30d
        self.history_90d = history_90d
        self.fetched_at = fetched_at

    def is_fresh(self, max_age_seconds: float = 300.0) -> bool:
        age = (utcnow() - self.fetched_at).total_seconds()
        return age < max_age_seconds

    def is_spiking(self, threshold_pct: float = 0.18) -> bool:
        """Return True if DVOL has spiked more than threshold in last hour."""
        return self.pct_change_1h > threshold_pct

    def regime_label(self, low_thresh: float = 35.0, high_thresh: float = 70.0) -> str:
        """Label DVOL regime based on rank."""
        if self.rank_30d < low_thresh:
            return "LOW_VOL"
        elif self.rank_30d > high_thresh:
            return "HIGH_VOL"
        else:
            return "NORMAL_VOL"


class DVOLCache:
    """
    Cache and compute DVOL rank metrics.

    Fetches Deribit historical volatility and computes percentile ranks
    across configurable windows.
    """

    def __init__(self, deribit_client: DeribitClient) -> None:
        self._client = deribit_client
        self._snapshot: Optional[DVOLSnapshot] = None
        self._cache_ttl = 300.0  # 5 minutes

    async def get_snapshot(self, force_refresh: bool = False) -> DVOLSnapshot:
        """
        Return current DVOL snapshot. Uses cache if fresh.
        """
        if not force_refresh and self._snapshot and self._snapshot.is_fresh(self._cache_ttl):
            log.debug("DVOL snapshot served from cache", current=self._snapshot.current)
            return self._snapshot

        snapshot = await self._fetch_and_compute()
        self._snapshot = snapshot
        return snapshot

    async def _fetch_and_compute(self) -> DVOLSnapshot:
        """Fetch DVOL history and compute all rank metrics."""
        hist = await self._client.get_historical_volatility("ETH")
        if not hist:
            log.warning("No DVOL history returned from Deribit")
            return self._empty_snapshot()

        # Sort by timestamp ascending
        hist_sorted = sorted(hist, key=lambda x: x.timestamp)
        values = [h.value for h in hist_sorted]

        if len(values) < 2:
            return self._empty_snapshot()

        current = values[-1]
        now = utcnow()

        # 30-day and 90-day windows (each Deribit DVOL data point is daily)
        hist_30d = values[-30:] if len(values) >= 30 else values
        hist_90d = values[-90:] if len(values) >= 90 else values

        rank_30d = self._percentile_rank(current, hist_30d)
        rank_90d = self._percentile_rank(current, hist_90d)

        # % changes
        pct_1h = 0.0
        if len(values) >= 2:
            # hourly data: last vs previous
            pct_1h = (values[-1] - values[-2]) / max(values[-2], 1e-6)

        pct_24h = 0.0
        if len(values) >= 25:
            pct_24h = (values[-1] - values[-25]) / max(values[-25], 1e-6)

        log.info(
            "DVOL snapshot computed",
            current=round(current, 2),
            rank_30d=round(rank_30d, 1),
            rank_90d=round(rank_90d, 1),
            pct_change_1h=round(pct_1h * 100, 2),
        )

        return DVOLSnapshot(
            current=current,
            rank_30d=rank_30d,
            rank_90d=rank_90d,
            pct_change_1h=pct_1h,
            pct_change_24h=pct_24h,
            history_30d=hist_30d,
            history_90d=hist_90d,
            fetched_at=now,
        )

    @staticmethod
    def _percentile_rank(value: float, series: List[float]) -> float:
        """
        Compute what percentile `value` sits at within `series`.
        Returns value in [0, 100].
        """
        if not series:
            return 50.0
        arr = np.array(series, dtype=float)
        count_below = float(np.sum(arr < value))
        return (count_below / len(arr)) * 100.0

    @staticmethod
    def _empty_snapshot() -> DVOLSnapshot:
        return DVOLSnapshot(
            current=0.0,
            rank_30d=50.0,
            rank_90d=50.0,
            pct_change_1h=0.0,
            pct_change_24h=0.0,
            history_30d=[],
            history_90d=[],
            fetched_at=utcnow(),
        )
