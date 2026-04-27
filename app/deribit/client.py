"""
app/deribit/client.py

Async Deribit REST API client.

Features:
  - httpx async client with connection pooling
  - Exponential backoff retry (tenacity)
  - Rate limiting (semaphore-based)
  - Auth token management (auto-refresh)
  - All responses validated via Pydantic models
  - Structured logging via logger.py
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import get_config
from app.deribit.endpoints import DeribitEndpoints
from app.deribit.models import (
    DeribitAuthToken,
    DeribitHistoricalVolatility,
    DeribitIndexPrice,
    DeribitInstrument,
    DeribitOHLCV,
    DeribitTicker,
    DeribitVolatilityIndex,
    OptionSummary,
)
from app.logger import get_logger
from app.utils.time_utils import compute_dte, compute_dte_int, is_quarterly_expiry, utcnow

log = get_logger("deribit")

UTC = timezone.utc

_RETRYABLE_EXCEPTIONS = (
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
)


class DeribitAPIError(Exception):
    """Raised when Deribit returns an error response."""

    def __init__(self, code: int, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"DeribitAPI error {code}: {message}")


class DeribitRateLimitError(DeribitAPIError):
    """Raised on 429 / rate limit Deribit error."""
    pass


class DeribitClient:
    """
    Async client for the Deribit REST API.

    Usage:
        async with DeribitClient() as client:
            instruments = await client.get_instruments()
    """

    def __init__(self) -> None:
        self._cfg = get_config()
        self._base_url = self._cfg.deribit_api_url
        self._client: Optional[httpx.AsyncClient] = None
        self._auth_token: Optional[DeribitAuthToken] = None
        self._token_issued_at: float = 0.0
        self._semaphore = asyncio.Semaphore(10)
        self._request_count = 0

    # ── Context manager ────────────────────────────────────────────────────

    async def __aenter__(self) -> "DeribitClient":
        await self.open()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()

    async def open(self) -> None:
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._cfg.deribit.request_timeout_seconds,
            limits=httpx.Limits(
                max_connections=20,
                max_keepalive_connections=10,
            ),
            headers={"Content-Type": "application/json"},
        )
        log.info("DeribitClient opened", base_url=self._base_url)

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
            log.info("DeribitClient closed")

    # ── Auth ───────────────────────────────────────────────────────────────

    def _is_token_valid(self) -> bool:
        if not self._auth_token:
            return False
        elapsed = time.time() - self._token_issued_at
        return elapsed < (self._auth_token.expires_in - 60)

    async def _ensure_auth(self) -> None:
        if self._is_token_valid():
            return
        client_id = self._cfg.deribit_client_id
        client_secret = self._cfg.deribit_client_secret
        if not client_id or not client_secret:
            return  # Paper mode — no auth needed
        params = DeribitEndpoints.auth_params(client_id, client_secret)
        result = await self._raw_request(DeribitEndpoints.AUTH, params, authenticated=False)
        self._auth_token = DeribitAuthToken(**result)
        self._token_issued_at = time.time()
        log.info("Deribit auth token refreshed", expires_in=self._auth_token.expires_in)

    # ── Core request logic ─────────────────────────────────────────────────

    async def _raw_request(
        self,
        endpoint: str,
        params: Optional[dict] = None,
        authenticated: bool = False,
    ) -> Any:
        if self._client is None:
            raise RuntimeError("DeribitClient not opened. Use async context manager.")

        headers: dict = {}
        if authenticated and self._auth_token:
            headers["Authorization"] = f"Bearer {self._auth_token.access_token}"

        async with self._semaphore:
            async for attempt in AsyncRetrying(
                retry=retry_if_exception_type(_RETRYABLE_EXCEPTIONS),
                stop=stop_after_attempt(self._cfg.deribit.max_retries),
                wait=wait_exponential(multiplier=1, min=1, max=10),
                reraise=True,
            ):
                with attempt:
                    response = await self._client.get(
                        endpoint,
                        params=params,
                        headers=headers,
                    )
                    self._request_count += 1

        if response.status_code == 429:
            raise DeribitRateLimitError(429, "Rate limit exceeded")

        response.raise_for_status()
        data = response.json()

        if "error" in data:
            err = data["error"]
            code = err.get("code", -1)
            msg = err.get("message", "Unknown error")
            if code == 10028:
                raise DeribitRateLimitError(code, msg)
            raise DeribitAPIError(code, msg)

        return data.get("result", data)

    async def _request(
        self,
        endpoint: str,
        params: Optional[dict] = None,
        need_auth: bool = False,
    ) -> Any:
        if need_auth:
            await self._ensure_auth()
        return await self._raw_request(endpoint, params, authenticated=need_auth)

    # ── Public API methods ─────────────────────────────────────────────────

    async def get_instruments(
        self,
        currency: str = "ETH",
        kind: str = "option",
    ) -> List[DeribitInstrument]:
        params = DeribitEndpoints.get_instruments_params(currency, kind)
        result = await self._request(DeribitEndpoints.GET_INSTRUMENTS, params)
        instruments = []
        for item in result:
            try:
                inst = DeribitInstrument(**item)
                instruments.append(inst)
            except Exception as e:
                log.warning("Failed to parse instrument", error=str(e), item=item.get("instrument_name"))
        log.debug("Fetched instruments", count=len(instruments), currency=currency)
        return instruments

    async def get_ticker(self, instrument_name: str) -> DeribitTicker:
        params = DeribitEndpoints.get_ticker_params(instrument_name)
        result = await self._request(DeribitEndpoints.GET_TICKER, params)
        return DeribitTicker(**result)

    async def get_book_summary_by_currency(
        self,
        currency: str = "ETH",
        kind: str = "option",
    ) -> List[dict]:
        params = DeribitEndpoints.get_book_summary_by_currency_params(currency, kind)
        result = await self._request(DeribitEndpoints.GET_BOOK_SUMMARY_BY_CURRENCY, params)
        return result if isinstance(result, list) else []

    async def get_index_price(self, index_name: str = "eth_usd") -> float:
        params = DeribitEndpoints.get_index_price_params(index_name)
        result = await self._request(DeribitEndpoints.GET_INDEX_PRICE, params)
        return float(result.get("index_price", 0.0))

    async def get_historical_volatility(
        self,
        currency: str = "ETH",
    ) -> List[DeribitHistoricalVolatility]:
        params = DeribitEndpoints.get_historical_volatility_params(currency)
        result = await self._request(DeribitEndpoints.GET_HISTORICAL_VOLATILITY, params)
        items = []
        for row in result:
            # Each row is [timestamp_ms, value]
            if isinstance(row, list) and len(row) >= 2:
                items.append(DeribitHistoricalVolatility(timestamp=row[0], value=row[1]))
        return items

    async def get_volatility_index_data(
        self,
        currency: str = "ETH",
        start_timestamp: Optional[int] = None,
        end_timestamp: Optional[int] = None,
        resolution: int = 3600,
    ) -> List[DeribitVolatilityIndex]:
        params = DeribitEndpoints.get_volatility_index_data_params(
            currency, start_timestamp, end_timestamp, resolution
        )
        result = await self._request(DeribitEndpoints.GET_VOLATILITY_INDEX_DATA, params)
        items = []
        if isinstance(result, dict):
            data = result.get("data", [])
            index_name = f"{currency.lower()}_dvol"
            for row in data:
                # row: [timestamp, open, high, low, close]
                if isinstance(row, list) and len(row) >= 5:
                    items.append(
                        DeribitVolatilityIndex(
                            index_name=index_name,
                            timestamp=row[0],
                            open=row[1],
                            high=row[2],
                            low=row[3],
                            close=row[4],
                        )
                    )
        return items

    async def get_tradingview_chart_data(
        self,
        instrument_name: str,
        resolution: str,
        start_timestamp: int,
        end_timestamp: int,
    ) -> List[DeribitOHLCV]:
        params = DeribitEndpoints.get_tradingview_chart_data_params(
            instrument_name, resolution, start_timestamp, end_timestamp
        )
        result = await self._request(DeribitEndpoints.GET_TRADINGVIEW_CHART_DATA, params)
        candles = []
        if isinstance(result, dict) and result.get("status") == "ok":
            ticks = result.get("ticks", [])
            opens = result.get("open", [])
            highs = result.get("high", [])
            lows = result.get("low", [])
            closes = result.get("close", [])
            volumes = result.get("volume", [])
            for i, ts in enumerate(ticks):
                try:
                    candles.append(
                        DeribitOHLCV(
                            timestamp=ts,
                            open=opens[i],
                            high=highs[i],
                            low=lows[i],
                            close=closes[i],
                            volume=volumes[i] if i < len(volumes) else 0.0,
                        )
                    )
                except (IndexError, KeyError):
                    pass
        return candles

    # ── Batch option summary fetch ─────────────────────────────────────────

    async def get_option_summaries(
        self,
        currency: str = "ETH",
    ) -> List[OptionSummary]:
        """
        Fetch all active ETH options with ticker data in bulk via book summary.
        Returns OptionSummary objects enriched with DTE and moneyness.
        """
        eth_spot = await self.get_index_price("eth_usd")
        summaries_raw = await self.get_book_summary_by_currency(currency, "option")
        now = utcnow()
        results: List[OptionSummary] = []

        for item in summaries_raw:
            try:
                instrument_name = item.get("instrument_name", "")
                from app.utils.time_utils import parse_instrument_name
                try:
                    parsed = parse_instrument_name(instrument_name)
                except Exception:
                    continue

                expiry_dt = parsed["expiry_date"]
                dte = compute_dte(expiry_dt, now)
                dte_int = compute_dte_int(expiry_dt, now)
                is_q = is_quarterly_expiry(expiry_dt)

                mark_price = float(item.get("mark_price", 0.0))
                bid_price = float(item.get("bid_price", 0.0)) if item.get("bid_price") else None
                ask_price = float(item.get("ask_price", 0.0)) if item.get("ask_price") else None
                mid = (bid_price + ask_price) / 2.0 if bid_price and ask_price else mark_price
                spread = (ask_price - bid_price) if bid_price is not None and ask_price is not None else None
                spread_pct = (spread / mid) if spread is not None and mid and mid > 0 else None
                strike = parsed["strike"]
                moneyness = strike / eth_spot if eth_spot > 0 else None

                summary = OptionSummary(
                    instrument_name=instrument_name,
                    option_type=parsed["option_type"],
                    strike=strike,
                    expiry_ts=int(expiry_dt.timestamp() * 1000),
                    expiry_dt=expiry_dt,
                    dte=dte,
                    dte_int=dte_int,
                    is_quarterly=is_q,
                    mark_price=mark_price,
                    mark_iv=item.get("mark_iv"),
                    bid_price=bid_price,
                    ask_price=ask_price,
                    mid_price=mid,
                    spread=spread,
                    spread_pct=spread_pct,
                    open_interest=float(item.get("open_interest", 0.0)),
                    volume_24h=float(item.get("volume", 0.0)),
                    underlying_price=float(item.get("underlying_price", eth_spot)),
                    delta=item.get("delta"),
                    gamma=item.get("gamma"),
                    vega=item.get("vega"),
                    theta=item.get("theta"),
                    moneyness=moneyness,
                )
                results.append(summary)
            except Exception as e:
                log.warning("Failed to build OptionSummary", error=str(e),
                            instrument=item.get("instrument_name"))

        log.debug("Option summaries fetched", count=len(results), spot=eth_spot)
        return results
