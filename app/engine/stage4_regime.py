"""
app/engine/stage4_regime.py

Stage 4: Market Regime Classification

Combines DVOL rank, IV/RV ratio, volatility trend, and ETH price structure
to classify the current market regime and determine which option strategies
are best suited to current conditions.

Regime labels:
  TRENDING_LOW_VOL    - Directional move with compressed vol (buy options)
  TRENDING_HIGH_VOL   - Directional move with expanded vol (careful on buying)
  RANGING_LOW_VOL     - Choppy market, vol compressed (sell premium)
  RANGING_HIGH_VOL    - Choppy market, vol elevated (sell premium / spreads)
  VOL_EXPANSION       - Vol regime shifting higher (buy volatility)
  VOL_COMPRESSION     - Vol regime shifting lower (sell volatility)
  UNCERTAIN           - No clear regime; reduce size or skip
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from app.config import get_config
from app.deribit.models import MarketSnapshot
from app.engine.stage2_volatility import VolatilityContext
from app.engine.stage3_eth_context import ETHContext
from app.logger import get_stage_logger

log = get_stage_logger(4, "regime")

# Strategy suitability per regime
_REGIME_STRATEGIES: dict[str, List[str]] = {
    "TRENDING_LOW_VOL": ["long_call", "long_put", "bull_call_spread", "bear_put_spread"],
    "TRENDING_HIGH_VOL": ["bull_call_spread", "bear_put_spread", "debit_spread"],
    "RANGING_LOW_VOL": ["short_strangle", "short_straddle", "iron_condor"],
    "RANGING_HIGH_VOL": ["iron_condor", "short_strangle", "credit_spread"],
    "VOL_EXPANSION": ["long_call", "long_put", "long_straddle", "long_strangle"],
    "VOL_COMPRESSION": ["short_strangle", "iron_condor", "calendar_spread"],
    "UNCERTAIN": [],
}


@dataclass
class RegimeResult:
    """Market regime classification result."""
    regime: str
    confidence: float  # 0.0 to 1.0
    preferred_strategies: List[str]
    bias: str  # from ETH context
    dvol_rank_30d: float
    iv_rv_ratio: float
    vol_regime: str
    trending: bool
    notes: List[str] = field(default_factory=list)

    @property
    def is_tradeable(self) -> bool:
        return self.regime != "UNCERTAIN" and self.confidence >= 0.40

    @property
    def allows_directional(self) -> bool:
        return any(s in ["long_call", "long_put"] for s in self.preferred_strategies)


def run(
    snapshot: MarketSnapshot,
    eth_ctx: ETHContext,
    vol_ctx: Optional[VolatilityContext] = None,
) -> RegimeResult:
    """
    Run Stage 4 regime classification.

    Args:
        snapshot:  Current market snapshot.
        eth_ctx:   Stage 3 ETH context result.
        vol_ctx:   Stage 2 volatility context (uses first available if None).

    Returns:
        RegimeResult with regime label, confidence, and preferred strategies.
    """
    cfg = get_config().vol
    log.info("Stage 4: Running regime classification", bias=eth_ctx.bias)

    dvol_rank = snapshot.dvol_rank_30d
    dvol_current = snapshot.dvol_current
    rv = snapshot.realized_vol_20d if hasattr(snapshot, "realized_vol_20d") else 0.60

    # Use provided vol context or derive from snapshot
    if vol_ctx:
        iv_rv_ratio = vol_ctx.iv_rv_ratio
        vol_regime = vol_ctx.vol_regime
        term_inversion = vol_ctx.term_inversion
        vol_compression = vol_ctx.vol_compression
        vol_expansion = vol_ctx.vol_expansion
    else:
        # Approximate from DVOL
        iv_rv_ratio = (dvol_current / 100.0) / max(rv, 0.01)
        vol_regime = _classify_from_ratio(iv_rv_ratio, cfg)
        term_inversion = False
        vol_compression = dvol_rank < cfg.vol_compression_rank_max
        vol_expansion = dvol_rank > cfg.vol_expansion_rank_min

    trending = eth_ctx.bias != "NEUTRAL" and eth_ctx.bias_strength >= 0.50
    bias = eth_ctx.bias
    notes: List[str] = []

    # ── Regime classification logic ────────────────────────────────────────
    regime, confidence = _classify_regime(
        trending=trending,
        bias_strength=eth_ctx.bias_strength,
        dvol_rank=dvol_rank,
        iv_rv_ratio=iv_rv_ratio,
        vol_compression=vol_compression,
        vol_expansion=vol_expansion,
        term_inversion=term_inversion,
        multi_tf_agreement=eth_ctx.multi_tf_agreement,
        cfg=cfg,
        notes=notes,
    )

    preferred = _REGIME_STRATEGIES.get(regime, [])

    # Filter preferred strategies based on directional bias
    if bias == "BULLISH":
        preferred = [s for s in preferred if "put" not in s or "bull" in s or "long_call" in s]
    elif bias == "BEARISH":
        preferred = [s for s in preferred if "call" not in s or "bear" in s or "long_put" in s]

    result = RegimeResult(
        regime=regime,
        confidence=confidence,
        preferred_strategies=preferred,
        bias=bias,
        dvol_rank_30d=dvol_rank,
        iv_rv_ratio=iv_rv_ratio,
        vol_regime=vol_regime,
        trending=trending,
        notes=notes,
    )

    log.info(
        "Stage 4: Regime classified",
        regime=regime,
        confidence=round(confidence, 2),
        trending=trending,
        dvol_rank=round(dvol_rank, 1),
        preferred_strategies=preferred[:3],
    )
    return result


def _classify_regime(
    trending: bool,
    bias_strength: float,
    dvol_rank: float,
    iv_rv_ratio: float,
    vol_compression: bool,
    vol_expansion: bool,
    term_inversion: bool,
    multi_tf_agreement: bool,
    cfg,
    notes: List[str],
) -> tuple[str, float]:
    """Core regime classification logic. Returns (regime, confidence)."""

    # Vol expansion / compression take priority
    if vol_expansion and iv_rv_ratio < cfg.iv_rv_ratio_cheap_threshold:
        notes.append("vol_expansion_cheap_iv")
        return "VOL_EXPANSION", 0.75

    if vol_compression and iv_rv_ratio > cfg.iv_rv_ratio_expensive_threshold:
        notes.append("vol_compression_expensive_iv")
        return "VOL_COMPRESSION", 0.75

    if term_inversion:
        notes.append("term_inversion_detected")

    low_vol = dvol_rank < cfg.dvol_rank_low_threshold
    high_vol = dvol_rank > cfg.dvol_rank_high_threshold

    if trending:
        if low_vol:
            conf = 0.65 + (bias_strength * 0.20) + (0.10 if multi_tf_agreement else 0.0)
            notes.append("trending_low_vol_regime")
            return "TRENDING_LOW_VOL", min(conf, 0.95)
        else:
            conf = 0.55 + (bias_strength * 0.15)
            notes.append("trending_high_vol_regime")
            return "TRENDING_HIGH_VOL", min(conf, 0.85)
    else:
        # Ranging
        if low_vol:
            conf = 0.60
            notes.append("ranging_low_vol_regime")
            return "RANGING_LOW_VOL", conf
        elif high_vol:
            conf = 0.65
            notes.append("ranging_high_vol_regime")
            return "RANGING_HIGH_VOL", conf
        else:
            return "UNCERTAIN", 0.35


def _classify_from_ratio(iv_rv_ratio: float, cfg) -> str:
    if iv_rv_ratio < cfg.iv_rv_ratio_cheap_threshold:
        return "CHEAP"
    elif iv_rv_ratio > cfg.iv_rv_ratio_very_expensive_threshold:
        return "VERY_EXPENSIVE"
    elif iv_rv_ratio > cfg.iv_rv_ratio_expensive_threshold:
        return "EXPENSIVE"
    return "FAIR"
