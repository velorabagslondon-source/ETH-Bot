"""
app/config.py

Central configuration for the ETH Deribit Options Signal Bot.

All scoring weights, thresholds, and operational parameters are defined here.
Engine files must never hard-code threshold constants — always import from config.

Environment loading:
  - Primary:  .env file in project root
  - Override: environment variables (higher priority than .env)
  - Nested:   SCORING__DIRECTIONAL_EDGE=20.0 overrides scoring.directional_edge

Startup validation:
  - ScoringWeights must sum to 100.0 (within ±0.01 tolerance)
  - All thresholds are range-checked at load time
  - Config is loaded once as a singleton via get_config()
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from typing import Annotated, Any, List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


# ---------------------------------------------------------------------------
# Sub-config models
# ---------------------------------------------------------------------------


class ScoringWeights(BaseModel):
    """
    Weights for the 11-component signal scoring model.
    Must sum to 100.0 (validated within WEIGHT_SUM_TOLERANCE).
    """

    WEIGHT_SUM_TOLERANCE: float = 0.05  # class constant, not a field

    directional_edge: float = Field(default=18.0, ge=0.0, le=50.0)
    volatility_edge: float = Field(default=16.0, ge=0.0, le=50.0)
    skew_dislocation: float = Field(default=10.0, ge=0.0, le=30.0)
    oi_volume_confirmation: float = Field(default=10.0, ge=0.0, le=30.0)
    strike_optimization: float = Field(default=9.0, ge=0.0, le=30.0)
    expiry_quality: float = Field(default=7.0, ge=0.0, le=20.0)
    liquidity_quality: float = Field(default=9.0, ge=0.0, le=30.0)
    payoff_asymmetry: float = Field(default=8.0, ge=0.0, le=25.0)
    expected_move_alignment: float = Field(default=7.0, ge=0.0, le=20.0)
    regime_fit: float = Field(default=4.0, ge=0.0, le=15.0)
    portfolio_clearance: float = Field(default=2.0, ge=0.0, le=10.0)

    @model_validator(mode="after")
    def validate_sum(self) -> "ScoringWeights":
        total = (
            self.directional_edge
            + self.volatility_edge
            + self.skew_dislocation
            + self.oi_volume_confirmation
            + self.strike_optimization
            + self.expiry_quality
            + self.liquidity_quality
            + self.payoff_asymmetry
            + self.expected_move_alignment
            + self.regime_fit
            + self.portfolio_clearance
        )
        if abs(total - 100.0) > self.WEIGHT_SUM_TOLERANCE:
            raise ValueError(
                f"ScoringWeights must sum to 100.0 (±{self.WEIGHT_SUM_TOLERANCE}). "
                f"Current sum: {total:.4f}. Adjust weights in .env or config."
            )
        return self

    def as_dict(self) -> dict[str, float]:
        """Return weights as a plain dict keyed by component name."""
        return {
            "directional_edge": self.directional_edge,
            "volatility_edge": self.volatility_edge,
            "skew_dislocation": self.skew_dislocation,
            "oi_volume_confirmation": self.oi_volume_confirmation,
            "strike_optimization": self.strike_optimization,
            "expiry_quality": self.expiry_quality,
            "liquidity_quality": self.liquidity_quality,
            "payoff_asymmetry": self.payoff_asymmetry,
            "expected_move_alignment": self.expected_move_alignment,
            "regime_fit": self.regime_fit,
            "portfolio_clearance": self.portfolio_clearance,
        }


class SignalGateConfig(BaseModel):
    """Score thresholds and grade-gate settings."""

    score_threshold_a_plus: float = Field(default=90.0, ge=80.0, le=100.0)
    score_threshold_a: float = Field(default=83.0, ge=70.0, le=95.0)
    score_threshold_b: float = Field(default=75.0, ge=60.0, le=90.0)
    send_b_grade: bool = Field(default=False)
    max_daily_signals: int = Field(default=3, ge=1, le=20)

    @model_validator(mode="after")
    def validate_threshold_order(self) -> "SignalGateConfig":
        if not (self.score_threshold_b < self.score_threshold_a < self.score_threshold_a_plus):
            raise ValueError(
                "Signal thresholds must satisfy: B < A < A+. "
                f"Got B={self.score_threshold_b}, A={self.score_threshold_a}, "
                f"A+={self.score_threshold_a_plus}"
            )
        return self


class FilterConfig(BaseModel):
    """Hard contract exclusion thresholds (Stage 1 of pipeline)."""

    min_dte: int = Field(default=4, ge=1, le=30)
    max_dte: int = Field(default=45, ge=7, le=180)
    min_open_interest: int = Field(default=50, ge=1)
    min_volume_24h: int = Field(default=10, ge=0)
    max_spread_pct: float = Field(default=0.10, ge=0.01, le=0.50)
    min_bid_value: float = Field(default=0.30, ge=0.0)
    min_mark_price: float = Field(default=0.50, ge=0.0)
    moneyness_lower: float = Field(default=0.72, ge=0.50, le=0.95)
    moneyness_upper: float = Field(default=1.28, ge=1.05, le=1.50)
    max_iv_divergence_volpts: float = Field(default=15.0, ge=1.0, le=50.0)
    wide_spread_threshold: float = Field(default=0.07, ge=0.01, le=0.30)

    @model_validator(mode="after")
    def validate_dte_order(self) -> "FilterConfig":
        if self.min_dte >= self.max_dte:
            raise ValueError(
                f"min_dte ({self.min_dte}) must be less than max_dte ({self.max_dte})."
            )
        return self

    @model_validator(mode="after")
    def validate_moneyness_order(self) -> "FilterConfig":
        if self.moneyness_lower >= 1.0 or self.moneyness_upper <= 1.0:
            raise ValueError(
                "moneyness_lower must be < 1.0 and moneyness_upper must be > 1.0."
            )
        return self


class VolatilityConfig(BaseModel):
    """IV/RV ratio bands and DVOL rank thresholds for regime classification."""

    iv_rv_ratio_cheap_threshold: float = Field(default=0.85, ge=0.5, le=1.0)
    iv_rv_ratio_expensive_threshold: float = Field(default=1.30, ge=1.0, le=3.0)
    iv_rv_ratio_very_expensive_threshold: float = Field(default=1.50, ge=1.0, le=4.0)
    dvol_rank_low_threshold: float = Field(default=35.0, ge=5.0, le=50.0)
    dvol_rank_high_threshold: float = Field(default=70.0, ge=50.0, le=95.0)
    vol_compression_rank_max: float = Field(default=25.0, ge=5.0, le=45.0)
    vol_expansion_rank_min: float = Field(default=70.0, ge=50.0, le=95.0)
    skew_z_score_threshold: float = Field(default=1.5, ge=0.5, le=4.0)
    term_inversion_vol_pts: float = Field(default=5.0, ge=1.0, le=30.0)
    dvol_rank_window_short_days: int = Field(default=30, ge=7, le=90)
    dvol_rank_window_long_days: int = Field(default=90, ge=30, le=365)
    realized_vol_lookback_days: int = Field(default=20, ge=5, le=60)


class EntryTimingConfig(BaseModel):
    """Entry timing engine parameters (Stage 6B)."""

    require_candle_close: bool = Field(default=True)
    entry_validity_minutes: int = Field(default=90, ge=10, le=480)
    do_not_chase_atr_multiple: float = Field(default=1.2, ge=0.5, le=5.0)
    invalidation_before_entry_pct: float = Field(default=1.5, ge=0.5, le=5.0)
    entry_reprice_tolerance_pct: float = Field(default=0.15, ge=0.05, le=0.50)
    slippage_bias_single: float = Field(default=0.10, ge=0.0, le=0.50)
    slippage_bias_spread: float = Field(default=0.15, ge=0.0, le=0.50)
    wide_spread_penalty_factor: float = Field(default=0.50, ge=0.0, le=2.0)
    breakout_volume_multiplier: float = Field(default=1.30, ge=1.0, le=3.0)
    pullback_rsi_max: float = Field(default=68.0, ge=50.0, le=80.0)
    momentum_candle_body_atr_fraction: float = Field(default=0.60, ge=0.30, le=1.0)
    premium_zone_tolerance_pct: float = Field(default=0.08, ge=0.01, le=0.30)


class ExitPlanConfig(BaseModel):
    """Exit engine defaults. All can be overridden per signal if logic demands."""

    target_1_gain_pct: float = Field(default=0.35, ge=0.10, le=0.80)
    target_2_gain_pct: float = Field(default=0.65, ge=0.30, le=1.50)
    max_loss_pct: float = Field(default=0.50, ge=0.20, le=1.0)
    time_stop_dte_fraction: float = Field(default=0.50, ge=0.20, le=0.90)
    invalidation_atr_multiple: float = Field(default=1.50, ge=0.50, le=5.0)
    iv_crush_dvol_drop_pct: float = Field(default=0.15, ge=0.05, le=0.50)
    expiry_forced_exit_dte: int = Field(default=2, ge=1, le=5)
    spread_deterioration_multiplier: float = Field(default=1.50, ge=1.10, le=3.0)
    partial_exit_size_pct: float = Field(default=0.50, ge=0.25, le=0.75)

    @model_validator(mode="after")
    def validate_target_order(self) -> "ExitPlanConfig":
        if self.target_1_gain_pct >= self.target_2_gain_pct:
            raise ValueError(
                f"target_1_gain_pct ({self.target_1_gain_pct}) must be less than "
                f"target_2_gain_pct ({self.target_2_gain_pct})."
            )
        return self


class PortfolioConfig(BaseModel):
    """Portfolio-level risk controls (Stage 9)."""

    max_concurrent_trades: int = Field(default=3, ge=1, le=10)
    max_daily_premium_risk_usd: float = Field(default=500.0, ge=10.0)
    max_same_direction_exposure: int = Field(default=2, ge=1, le=5)
    max_same_expiry_cluster: int = Field(default=2, ge=1, le=5)
    regime_cooldown_minutes: int = Field(default=120, ge=0, le=1440)
    loss_streak_threshold: int = Field(default=3, ge=2, le=10)
    loss_streak_cooldown_hours: int = Field(default=12, ge=1, le=72)
    duplicate_signal_lookback_hours: int = Field(default=4, ge=1, le=24)
    duplicate_strike_tolerance_usd: float = Field(default=50.0, ge=0.0)
    unit_size_usd: float = Field(default=100.0, ge=1.0)


class EventRiskConfig(BaseModel):
    """Event risk engine thresholds and hard-block durations (Stage 0)."""

    # Hard-block triggers
    eth_1h_shock_threshold_pct: float = Field(default=4.5, ge=1.0, le=20.0)
    shock_block_minutes: int = Field(default=60, ge=5, le=480)

    dvol_spike_threshold_pct: float = Field(default=0.18, ge=0.05, le=0.80)
    dvol_spike_block_minutes: int = Field(default=45, ge=5, le=480)

    oi_jump_threshold_pct: float = Field(default=0.25, ge=0.05, le=1.0)
    oi_jump_block_minutes: int = Field(default=30, ge=5, le=240)

    quote_deterioration_chain_pct: float = Field(default=0.40, ge=0.10, le=1.0)
    quote_deterioration_block_mins: int = Field(default=30, ge=5, le=240)

    term_inversion_threshold_vpts: float = Field(default=10.0, ge=1.0, le=50.0)
    term_inversion_block_minutes: int = Field(default=45, ge=5, le=480)

    # Soft penalty values (subtracted from score, do not block)
    severity_medium_penalty: int = Field(default=8, ge=0, le=30)
    severity_low_penalty: int = Field(default=0, ge=0, le=15)
    dvol_high_rank_penalty: int = Field(default=8, ge=0, le=20)
    quarterly_expiry_proximity_days: int = Field(default=3, ge=1, le=14)
    quarterly_expiry_penalty: int = Field(default=5, ge=0, le=20)
    eth_24h_large_move_pct: float = Field(default=6.0, ge=2.0, le=20.0)
    eth_24h_large_move_penalty: int = Field(default=6, ge=0, le=20)


class DashboardConfig(BaseModel):
    """FastAPI dashboard settings."""

    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8080, ge=1024, le=65535)
    enable_dashboard: bool = Field(default=True)
    cors_origins: List[str] = Field(default=["*"])


class DeribitConfig(BaseModel):
    """Deribit API settings."""

    base_url: str = Field(default="https://www.deribit.com/api/v2")
    ws_url: str = Field(default="wss://www.deribit.com/ws/api/v2")
    testnet_base_url: str = Field(default="https://test.deribit.com/api/v2")
    testnet_ws_url: str = Field(default="wss://test.deribit.com/ws/api/v2")
    use_testnet: bool = Field(default=False)
    request_timeout_seconds: int = Field(default=15, ge=5, le=60)
    max_retries: int = Field(default=3, ge=1, le=10)
    retry_delay_seconds: float = Field(default=2.0, ge=0.5, le=30.0)
    rate_limit_requests_per_second: float = Field(default=5.0, ge=0.5, le=20.0)


class BinanceConfig(BaseModel):
    """Binance OHLCV data client settings."""

    base_url: str = Field(default="https://api.binance.com")
    symbol: str = Field(default="ETHUSDT")
    request_timeout_seconds: int = Field(default=10, ge=5, le=30)
    max_retries: int = Field(default=3, ge=1, le=10)
    ohlcv_cache_refresh_minutes: int = Field(default=15, ge=5, le=60)
    candle_limit_per_request: int = Field(default=200, ge=50, le=1000)


# ---------------------------------------------------------------------------
# Root application settings
# ---------------------------------------------------------------------------


class AppConfig(BaseSettings):
    """
    Root application configuration.

    All sub-configs can be overridden via environment variables using
    double-underscore delimiter:
      SCORING__DIRECTIONAL_EDGE=20.0
      PORTFOLIO__MAX_CONCURRENT_TRADES=2
      FILTER__MAX_SPREAD_PCT=0.08
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Credentials ──────────────────────────────────────────────────────────
    telegram_bot_token: str = Field(default="")
    telegram_chat_id: str = Field(default="")
    # NoDecode disables pydantic-settings' JSON decoding so that the field
    # validator below can parse the comma-separated string from .env / env vars.
    telegram_admin_ids: Annotated[List[int], NoDecode] = Field(default_factory=list)
    deribit_client_id: str = Field(default="")
    deribit_client_secret: str = Field(default="")

    # ── Database ─────────────────────────────────────────────────────────────
    # Sync SQLAlchemy URL — uses the stdlib `sqlite3` driver (no greenlet,
    # no aiosqlite). The repository wraps blocking calls in asyncio.to_thread
    # to keep the async API surface for callers.
    database_url: str = Field(
        default="sqlite:///./data/signals.db"
    )

    # ── Operational mode ─────────────────────────────────────────────────────
    paper_mode: bool = Field(default=True)
    scan_interval_seconds: int = Field(default=120, ge=30, le=3600)
    log_level: str = Field(default="INFO")
    log_dir: str = Field(default="logs")
    data_dir: str = Field(default="data")
    reports_dir: str = Field(default="reports")
    events_file: str = Field(default="data/events.json")

    # ── Sub-configs ───────────────────────────────────────────────────────────
    scoring: ScoringWeights = Field(default_factory=ScoringWeights)
    gate: SignalGateConfig = Field(default_factory=SignalGateConfig)
    filters: FilterConfig = Field(default_factory=FilterConfig)
    vol: VolatilityConfig = Field(default_factory=VolatilityConfig)
    entry: EntryTimingConfig = Field(default_factory=EntryTimingConfig)
    exits: ExitPlanConfig = Field(default_factory=ExitPlanConfig)
    portfolio: PortfolioConfig = Field(default_factory=PortfolioConfig)
    events: EventRiskConfig = Field(default_factory=EventRiskConfig)
    dashboard: DashboardConfig = Field(default_factory=DashboardConfig)
    deribit: DeribitConfig = Field(default_factory=DeribitConfig)
    binance: BinanceConfig = Field(default_factory=BinanceConfig)

    # ── Validators ────────────────────────────────────────────────────────────

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper = v.upper()
        if upper not in allowed:
            raise ValueError(f"log_level must be one of {allowed}. Got: {v!r}")
        return upper

    @field_validator("telegram_admin_ids", mode="before")
    @classmethod
    def parse_admin_ids(cls, v: Any) -> List[int]:
        """Accept comma-separated string from env: TELEGRAM_ADMIN_IDS=123,456"""
        if isinstance(v, str):
            if not v.strip():
                return []
            return [int(x.strip()) for x in v.split(",") if x.strip()]
        return v

    @model_validator(mode="after")
    def validate_credentials_in_live_mode(self) -> "AppConfig":
        if not self.paper_mode:
            missing = []
            if not self.telegram_bot_token:
                missing.append("TELEGRAM_BOT_TOKEN")
            if not self.telegram_chat_id:
                missing.append("TELEGRAM_CHAT_ID")
            if not self.deribit_client_id:
                missing.append("DERIBIT_CLIENT_ID")
            if not self.deribit_client_secret:
                missing.append("DERIBIT_CLIENT_SECRET")
            if missing:
                raise ValueError(
                    f"Live mode requires these env vars to be set: {missing}"
                )
        return self

    # ── Helper properties ─────────────────────────────────────────────────────

    @property
    def deribit_api_url(self) -> str:
        return (
            self.deribit.testnet_base_url
            if self.deribit.use_testnet
            else self.deribit.base_url
        )

    @property
    def deribit_ws_url(self) -> str:
        return (
            self.deribit.testnet_ws_url
            if self.deribit.use_testnet
            else self.deribit.ws_url
        )

    def is_admin(self, user_id: int) -> bool:
        """Check whether a Telegram user ID has admin privileges."""
        return user_id in self.telegram_admin_ids

    def summary(self) -> dict[str, Any]:
        """Return a safe (no secrets) summary for logging/dashboard."""
        return {
            "paper_mode": self.paper_mode,
            "scan_interval_seconds": self.scan_interval_seconds,
            "log_level": self.log_level,
            "use_testnet": self.deribit.use_testnet,
            "signal_threshold_a_plus": self.gate.score_threshold_a_plus,
            "signal_threshold_a": self.gate.score_threshold_a,
            "signal_threshold_b": self.gate.score_threshold_b,
            "max_daily_signals": self.gate.max_daily_signals,
            "max_concurrent_trades": self.portfolio.max_concurrent_trades,
            "max_daily_premium_usd": self.portfolio.max_daily_premium_risk_usd,
            "scoring_weights": self.scoring.as_dict(),
        }


# ---------------------------------------------------------------------------
# Singleton accessor
# ---------------------------------------------------------------------------

_config_instance: Optional[AppConfig] = None


@lru_cache(maxsize=1)
def get_config() -> AppConfig:
    """
    Load and return the global AppConfig singleton.

    Uses lru_cache so config is only parsed once per process.
    To reload (e.g. in tests), call get_config.cache_clear() first.
    """
    return AppConfig()


def reload_config() -> AppConfig:
    """
    Force a config reload. Useful in tests or after .env file changes.
    Clears the lru_cache and re-instantiates AppConfig.
    """
    global _config_instance
    get_config.cache_clear()
    _config_instance = None
    return get_config()


# ---------------------------------------------------------------------------
# .env.example generator (callable from CLI / setup scripts)
# ---------------------------------------------------------------------------

ENV_EXAMPLE_CONTENT = """\
# ─────────────────────────────────────────────
# ETH Deribit Options Signal Bot — .env.example
# Copy to .env and fill in real values.
# ─────────────────────────────────────────────

# Telegram
TELEGRAM_BOT_TOKEN=your_bot_token_here
TELEGRAM_CHAT_ID=your_channel_or_chat_id
TELEGRAM_ADMIN_IDS=123456789,987654321

# Deribit API credentials (leave empty for paper mode)
DERIBIT_CLIENT_ID=
DERIBIT_CLIENT_SECRET=

# Operational
PAPER_MODE=true
SCAN_INTERVAL_SECONDS=120
LOG_LEVEL=INFO

# Database (sync sqlite — no greenlet/aiosqlite needed)
DATABASE_URL=sqlite:///./data/signals.db

# Deribit settings
DERIBIT__USE_TESTNET=false
DERIBIT__REQUEST_TIMEOUT_SECONDS=15
DERIBIT__MAX_RETRIES=3

# Signal gate (override defaults)
GATE__SCORE_THRESHOLD_A_PLUS=90.0
GATE__SCORE_THRESHOLD_A=83.0
GATE__SCORE_THRESHOLD_B=75.0
GATE__SEND_B_GRADE=false
GATE__MAX_DAILY_SIGNALS=3

# Filter thresholds
FILTER__MAX_SPREAD_PCT=0.10
FILTER__MIN_BID_VALUE=0.30
FILTER__MIN_DTE=4
FILTER__MAX_DTE=45

# Portfolio risk
PORTFOLIO__MAX_CONCURRENT_TRADES=3
PORTFOLIO__MAX_DAILY_PREMIUM_RISK_USD=500.0
PORTFOLIO__MAX_SAME_DIRECTION_EXPOSURE=2
PORTFOLIO__LOSS_STREAK_THRESHOLD=3
PORTFOLIO__LOSS_STREAK_COOLDOWN_HOURS=12
PORTFOLIO__UNIT_SIZE_USD=100.0

# Entry timing
ENTRY__REQUIRE_CANDLE_CLOSE=true
ENTRY__ENTRY_VALIDITY_MINUTES=90
ENTRY__DO_NOT_CHASE_ATR_MULTIPLE=1.2
ENTRY__SLIPPAGE_BIAS_SPREAD=0.15

# Exit plan defaults
EXITS__TARGET_1_GAIN_PCT=0.35
EXITS__TARGET_2_GAIN_PCT=0.65
EXITS__MAX_LOSS_PCT=0.50
EXITS__TIME_STOP_DTE_FRACTION=0.50
EXITS__INVALIDATION_ATR_MULTIPLE=1.50

# Event risk hard-blocks
EVENTS__ETH_1H_SHOCK_THRESHOLD_PCT=4.5
EVENTS__DVOL_SPIKE_THRESHOLD_PCT=0.18
EVENTS__OI_JUMP_THRESHOLD_PCT=0.25
EVENTS__QUOTE_DETERIORATION_CHAIN_PCT=0.40

# Scoring weights (must sum to 100.0 ± 0.05)
SCORING__DIRECTIONAL_EDGE=18.0
SCORING__VOLATILITY_EDGE=16.0
SCORING__SKEW_DISLOCATION=10.0
SCORING__OI_VOLUME_CONFIRMATION=10.0
SCORING__STRIKE_OPTIMIZATION=9.0
SCORING__EXPIRY_QUALITY=7.0
SCORING__LIQUIDITY_QUALITY=9.0
SCORING__PAYOFF_ASYMMETRY=8.0
SCORING__EXPECTED_MOVE_ALIGNMENT=7.0
SCORING__REGIME_FIT=4.0
SCORING__PORTFOLIO_CLEARANCE=2.0

# Dashboard
DASHBOARD__PORT=8080
DASHBOARD__ENABLE_DASHBOARD=true
"""


def write_env_example(path: str = ".env.example") -> None:
    """Write the .env.example file to disk."""
    with open(path, "w", encoding="utf-8") as f:
        f.write(ENV_EXAMPLE_CONTENT)
