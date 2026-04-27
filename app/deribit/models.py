"""
app/deribit/models.py

Pydantic models for Deribit API data structures.
All fields use snake_case internally; alias from Deribit camelCase/snake responses.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class DeribitInstrument(BaseModel):
    """Represents a single option instrument from Deribit."""
    instrument_name: str
    base_currency: str
    quote_currency: str
    kind: str  # "option"
    option_type: Optional[str] = None  # "call" or "put"
    strike: Optional[float] = None
    expiration_timestamp: int  # ms
    is_active: bool
    tick_size: float
    min_trade_amount: float
    contract_size: float = 1.0
    settlement_period: Optional[str] = None  # "month", "week", etc.

    @property
    def expiry_dt(self) -> datetime:
        from datetime import timezone
        return datetime.fromtimestamp(self.expiration_timestamp / 1000.0, tz=timezone.utc)


class DeribitTicker(BaseModel):
    """Ticker snapshot for a single option instrument."""
    instrument_name: str
    timestamp: int
    state: str  # "open", "closed"
    mark_price: float
    mark_iv: Optional[float] = None
    bid_price: Optional[float] = None
    ask_price: Optional[float] = None
    last_price: Optional[float] = None
    best_bid_amount: Optional[float] = None
    best_ask_amount: Optional[float] = None
    open_interest: float = 0.0
    volume: float = 0.0
    volume_usd: Optional[float] = None
    underlying_price: Optional[float] = None
    underlying_index: Optional[str] = None
    interest_rate: Optional[float] = None
    delivery_price: Optional[float] = None
    # Greeks
    delta: Optional[float] = None
    gamma: Optional[float] = None
    vega: Optional[float] = None
    theta: Optional[float] = None
    rho: Optional[float] = None

    @property
    def mid_price(self) -> Optional[float]:
        if self.bid_price is not None and self.ask_price is not None:
            return (self.bid_price + self.ask_price) / 2.0
        return self.mark_price

    @property
    def spread(self) -> Optional[float]:
        if self.bid_price is not None and self.ask_price is not None:
            return self.ask_price - self.bid_price
        return None

    @property
    def spread_pct(self) -> Optional[float]:
        mid = self.mid_price
        sp = self.spread
        if mid and mid > 0 and sp is not None:
            return sp / mid
        return None


class DeribitOrderBook(BaseModel):
    """Full order book snapshot."""
    instrument_name: str
    timestamp: int
    bids: List[List[float]] = Field(default_factory=list)  # [[price, amount], ...]
    asks: List[List[float]] = Field(default_factory=list)
    change_id: Optional[int] = None
    state: str = "open"

    @property
    def best_bid(self) -> Optional[float]:
        return self.bids[0][0] if self.bids else None

    @property
    def best_ask(self) -> Optional[float]:
        return self.asks[0][0] if self.asks else None


class DeribitIndexPrice(BaseModel):
    """ETH index price (spot price from Deribit)."""
    index_name: str
    price: float
    timestamp: Optional[int] = None


class DeribitVolatilityIndex(BaseModel):
    """DVOL volatility index value."""
    index_name: str  # "eth_dvol"
    open: float
    high: float
    low: float
    close: float
    timestamp: int  # ms

    @property
    def value(self) -> float:
        return self.close


class DeribitHistoricalVolatility(BaseModel):
    """Single data point from historical DVOL data."""
    timestamp: int  # ms
    value: float


class DeribitTrade(BaseModel):
    """Single trade record from the public trades endpoint."""
    trade_id: str
    instrument_name: str
    direction: str  # "buy" or "sell"
    price: float
    amount: float
    iv: Optional[float] = None
    index_price: Optional[float] = None
    timestamp: int
    trade_seq: int


class DeribitOHLCV(BaseModel):
    """OHLCV candle data point."""
    timestamp: int  # ms open time
    open: float
    high: float
    low: float
    close: float
    volume: float
    cost: Optional[float] = None  # volume in USD


class DeribitAuthToken(BaseModel):
    """Authentication token from Deribit OAuth."""
    access_token: str
    token_type: str
    expires_in: int
    refresh_token: str
    scope: str
    issued_at: Optional[int] = None  # ms timestamp when issued


class OptionSummary(BaseModel):
    """
    Enriched option summary combining instrument + ticker data.
    This is the primary data object passed through the engine pipeline.
    """
    # Instrument fields
    instrument_name: str
    option_type: str  # "call" or "put"
    strike: float
    expiry_ts: int
    expiry_dt: datetime

    # Computed from time_utils
    dte: float
    dte_int: int
    is_quarterly: bool = False

    # Ticker fields
    mark_price: float
    mark_iv: Optional[float] = None
    bid_price: Optional[float] = None
    ask_price: Optional[float] = None
    mid_price: Optional[float] = None
    spread: Optional[float] = None
    spread_pct: Optional[float] = None
    open_interest: float = 0.0
    volume_24h: float = 0.0
    underlying_price: float = 0.0

    # Greeks
    delta: Optional[float] = None
    gamma: Optional[float] = None
    vega: Optional[float] = None
    theta: Optional[float] = None

    # Computed
    moneyness: Optional[float] = None  # strike / spot

    # Enrichment flags (set by pipeline stages)
    passed_filter: bool = False
    filter_reject_reason: Optional[str] = None

    class Config:
        arbitrary_types_allowed = True


class MarketSnapshot(BaseModel):
    """
    Complete market snapshot used as input to the engine pipeline.
    Assembled once per scan cycle.
    """
    scan_id: str
    timestamp: datetime
    eth_spot: float
    dvol_current: float
    dvol_rank_30d: float
    dvol_rank_90d: float
    realized_vol_20d: float
    options: List[OptionSummary] = Field(default_factory=list)
    eth_ohlcv_1h: List[DeribitOHLCV] = Field(default_factory=list)
    eth_ohlcv_4h: List[DeribitOHLCV] = Field(default_factory=list)
    eth_ohlcv_1d: List[DeribitOHLCV] = Field(default_factory=list)
    event_risk_active: bool = False
    event_risk_reason: Optional[str] = None

    class Config:
        arbitrary_types_allowed = True
