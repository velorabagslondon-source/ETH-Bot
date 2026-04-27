"""
app/market_data/price_client.py

ETH price and OHLCV data client.
Fetches candle data from Deribit (ETH perpetual index) for technical analysis.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import numpy as np

from app.deribit.client import DeribitClient
from app.deribit.models import DeribitOHLCV
from app.logger import get_logger
from app.utils.math_utils import atr, ema, rsi
from app.utils.time_utils import utcnow

log = get_logger("price_client")
UTC = timezone.utc

# Deribit index instrument used for OHLCV data
ETH_INDEX_INSTRUMENT = "ETH-PERPETUAL"

# Resolution map: human label → Deribit resolution string
RESOLUTION_MAP = {
    "1m": "1",
    "5m": "5",
    "15m": "15",
    "1h": "60",
    "4h": "240",
    "1d": "1D",
}


class OHLCVSeries:
    """
    Wrapper around a list of DeribitOHLCV candles with numpy arrays for math.
    """

    def __init__(self, candles: List[DeribitOHLCV]) -> None:
        self.candles = sorted(candles, key=lambda c: c.timestamp)
        self._opens: Optional[np.ndarray] = None
        self._highs: Optional[np.ndarray] = None
        self._lows: Optional[np.ndarray] = None
        self._closes: Optional[np.ndarray] = None
        self._volumes: Optional[np.ndarray] = None

    def _build_arrays(self) -> None:
        if not self.candles:
            self._opens = np.array([])
            self._highs = np.array([])
            self._lows = np.array([])
            self._closes = np.array([])
            self._volumes = np.array([])
            return
        self._opens = np.array([c.open for c in self.candles], dtype=float)
        self._highs = np.array([c.high for c in self.candles], dtype=float)
        self._lows = np.array([c.low for c in self.candles], dtype=float)
        self._closes = np.array([c.close for c in self.candles], dtype=float)
        self._volumes = np.array([c.volume for c in self.candles], dtype=float)

    @property
    def opens(self) -> np.ndarray:
        if self._opens is None:
            self._build_arrays()
        return self._opens  # type: ignore[return-value]

    @property
    def highs(self) -> np.ndarray:
        if self._highs is None:
            self._build_arrays()
        return self._highs  # type: ignore[return-value]

    @property
    def lows(self) -> np.ndarray:
        if self._lows is None:
            self._build_arrays()
        return self._lows  # type: ignore[return-value]

    @property
    def closes(self) -> np.ndarray:
        if self._closes is None:
            self._build_arrays()
        return self._closes  # type: ignore[return-value]

    @property
    def volumes(self) -> np.ndarray:
        if self._volumes is None:
            self._build_arrays()
        return self._volumes  # type: ignore[return-value]

    @property
    def last_close(self) -> float:
        if not self.candles:
            return 0.0
        return self.candles[-1].close

    @property
    def last_open(self) -> float:
        if not self.candles:
            return 0.0
        return self.candles[-1].open

    @property
    def last_high(self) -> float:
        if not self.candles:
            return 0.0
        return self.candles[-1].high

    @property
    def last_low(self) -> float:
        if not self.candles:
            return 0.0
        return self.candles[-1].low

    @property
    def last_volume(self) -> float:
        if not self.candles:
            return 0.0
        return self.candles[-1].volume

    def get_atr(self, period: int = 14) -> float:
        if len(self.candles) < period + 1:
            return float("nan")
        atr_vals = atr(self.highs, self.lows, self.closes, period)
        return float(atr_vals[-1])

    def get_rsi(self, period: int = 14) -> float:
        if len(self.candles) < period + 1:
            return float("nan")
        rsi_vals = rsi(self.closes, period)
        return float(rsi_vals[-1])

    def get_ema(self, period: int) -> float:
        if len(self.candles) < period:
            return float("nan")
        ema_vals = ema(self.closes, period)
        return float(ema_vals[-1])

    def avg_volume(self, lookback: int = 20) -> float:
        if len(self.volumes) == 0:
            return 0.0
        return float(np.mean(self.volumes[-lookback:]))

    def __len__(self) -> int:
        return len(self.candles)


class PriceClient:
    """
    Fetches ETH OHLCV candle data from Deribit.
    Returns OHLCVSeries for use in the engine pipeline.
    """

    def __init__(self, deribit_client: DeribitClient) -> None:
        self._client = deribit_client
        self._cache: Dict[str, Tuple[float, OHLCVSeries]] = {}
        self._cache_ttl = 60.0  # seconds

    def _cache_key(self, resolution: str, bars: int) -> str:
        return f"{resolution}:{bars}"

    def _is_cached(self, key: str) -> bool:
        if key not in self._cache:
            return False
        ts, _ = self._cache[key]
        return (time.time() - ts) < self._cache_ttl

    async def get_ohlcv(
        self,
        resolution: str = "1h",
        bars: int = 200,
        instrument: str = ETH_INDEX_INSTRUMENT,
    ) -> OHLCVSeries:
        """
        Fetch OHLCV candles for the given resolution.

        Args:
            resolution: "1m", "5m", "15m", "1h", "4h", "1d"
            bars:       Number of bars to fetch
            instrument: Deribit instrument name

        Returns:
            OHLCVSeries with sorted candles.
        """
        key = self._cache_key(resolution, bars)
        if self._is_cached(key):
            _, series = self._cache[key]
            log.debug("OHLCV served from cache", resolution=resolution, bars=len(series))
            return series

        deribit_res = RESOLUTION_MAP.get(resolution, "60")
        now_ms = int(utcnow().timestamp() * 1000)

        # Calculate start time based on resolution and bars needed
        resolution_seconds = self._resolution_to_seconds(resolution)
        start_ms = now_ms - (bars * resolution_seconds * 1000) - (resolution_seconds * 1000 * 5)

        candles = await self._client.get_tradingview_chart_data(
            instrument_name=instrument,
            resolution=deribit_res,
            start_timestamp=start_ms,
            end_timestamp=now_ms,
        )

        series = OHLCVSeries(candles[-bars:] if len(candles) > bars else candles)
        self._cache[key] = (time.time(), series)
        log.debug("OHLCV fetched", resolution=resolution, candles=len(series), instrument=instrument)
        return series

    async def get_eth_spot(self) -> float:
        return await self._client.get_index_price("eth_usd")

    async def get_multi_resolution(
        self,
        resolutions: List[str] = ["1h", "4h", "1d"],
        bars: int = 200,
    ) -> Dict[str, OHLCVSeries]:
        """Fetch multiple resolutions concurrently."""
        import asyncio
        tasks = {r: self.get_ohlcv(r, bars) for r in resolutions}
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)
        output: Dict[str, OHLCVSeries] = {}
        for res, result in zip(tasks.keys(), results):
            if isinstance(result, Exception):
                log.error("Failed to fetch OHLCV", resolution=res, error=str(result))
                output[res] = OHLCVSeries([])
            else:
                output[res] = result  # type: ignore[assignment]
        return output

    @staticmethod
    def _resolution_to_seconds(resolution: str) -> int:
        mapping = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
        return mapping.get(resolution, 3600)
