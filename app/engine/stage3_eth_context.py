"""
app/engine/stage3_eth_context.py

Stage 3: ETH Directional Context Engine

Analyzes ETH spot price structure to determine:
  - Directional bias (BULLISH / BEARISH / NEUTRAL)
  - EMA alignment score
  - RSI momentum context
  - Bollinger Band position
  - ATR-based momentum
  - Support/resistance proximity
  - Multi-timeframe trend agreement
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np

from app.config import get_config
from app.deribit.models import MarketSnapshot
from app.logger import get_stage_logger
from app.market_data.price_client import OHLCVSeries
from app.utils.math_utils import (
    atr,
    bollinger_bands,
    ema_alignment_score,
    pivot_highs,
    pivot_lows,
    price_momentum_pct,
    rsi,
)

log = get_stage_logger(3, "eth_context")


@dataclass
class ETHContext:
    """ETH directional and technical context."""
    bias: str  # BULLISH / BEARISH / NEUTRAL
    bias_strength: float  # 0.0 to 1.0
    ema_alignment_score: float
    rsi_1h: float
    rsi_4h: float
    rsi_1d: float
    atr_1h: float
    atr_4h: float
    bb_position_1h: float  # 0=lower band, 0.5=mid, 1=upper band
    momentum_1h_pct: float
    momentum_24h_pct: float
    nearest_support: Optional[float]
    nearest_resistance: Optional[float]
    distance_to_support_pct: Optional[float]
    distance_to_resistance_pct: Optional[float]
    multi_tf_agreement: bool  # True if 1h, 4h, 1d all agree
    notes: List[str] = field(default_factory=list)


def run(snapshot: MarketSnapshot) -> ETHContext:
    """
    Run Stage 3 ETH context analysis.

    Returns:
        ETHContext with directional bias and technical indicators.
    """
    log.info("Stage 3: Running ETH context analysis", spot=snapshot.eth_spot)

    ohlcv_1h = OHLCVSeries(snapshot.eth_ohlcv_1h)
    ohlcv_4h = OHLCVSeries(snapshot.eth_ohlcv_4h)
    ohlcv_1d = OHLCVSeries(snapshot.eth_ohlcv_1d)
    spot = snapshot.eth_spot

    # EMA alignment (1h primary)
    ema_score_1h, bias_1h = ema_alignment_score(ohlcv_1h.closes, (20, 50, 200))
    ema_score_4h, bias_4h = ema_alignment_score(ohlcv_4h.closes, (20, 50, 200))
    ema_score_1d, bias_1d = ema_alignment_score(ohlcv_1d.closes, (20, 50, 200))

    # RSI
    rsi_1h = _last_rsi(ohlcv_1h)
    rsi_4h = _last_rsi(ohlcv_4h)
    rsi_1d = _last_rsi(ohlcv_1d)

    # ATR
    atr_1h = ohlcv_1h.get_atr(14)
    atr_4h = ohlcv_4h.get_atr(14)

    # Bollinger Band position (1h)
    bb_pos = _bb_position(ohlcv_1h, spot)

    # Momentum
    mom_1h = price_momentum_pct(ohlcv_1h.closes, lookback=1)
    mom_24h = price_momentum_pct(ohlcv_1d.closes, lookback=1)

    # Pivots for support/resistance
    nearest_sup, nearest_res = _find_sr_levels(ohlcv_4h, spot)
    dist_sup = ((spot - nearest_sup) / spot * 100.0) if nearest_sup else None
    dist_res = ((nearest_res - spot) / spot * 100.0) if nearest_res else None

    # Multi-TF agreement
    multi_tf = (bias_1h == bias_4h == bias_1d) and bias_1h != "NEUTRAL"

    # Compute composite bias
    bias, bias_strength = _determine_composite_bias(
        bias_1h, ema_score_1h,
        bias_4h, ema_score_4h,
        bias_1d, ema_score_1d,
    )

    notes: List[str] = []
    if multi_tf:
        notes.append(f"multi_tf_agreement:{bias}")
    if rsi_1h > 70:
        notes.append("rsi_1h_overbought")
    elif rsi_1h < 30:
        notes.append("rsi_1h_oversold")

    ctx = ETHContext(
        bias=bias,
        bias_strength=bias_strength,
        ema_alignment_score=ema_score_1h,
        rsi_1h=rsi_1h,
        rsi_4h=rsi_4h,
        rsi_1d=rsi_1d,
        atr_1h=atr_1h if not np.isnan(atr_1h) else 0.0,
        atr_4h=atr_4h if not np.isnan(atr_4h) else 0.0,
        bb_position_1h=bb_pos,
        momentum_1h_pct=mom_1h if not np.isnan(mom_1h) else 0.0,
        momentum_24h_pct=mom_24h if not np.isnan(mom_24h) else 0.0,
        nearest_support=nearest_sup,
        nearest_resistance=nearest_res,
        distance_to_support_pct=dist_sup,
        distance_to_resistance_pct=dist_res,
        multi_tf_agreement=multi_tf,
        notes=notes,
    )

    log.info(
        "Stage 3: ETH context computed",
        bias=bias,
        strength=round(bias_strength, 2),
        rsi_1h=round(rsi_1h, 1),
        multi_tf=multi_tf,
    )
    return ctx


def _last_rsi(ohlcv: OHLCVSeries, period: int = 14) -> float:
    if len(ohlcv) < period + 2:
        return 50.0
    vals = rsi(ohlcv.closes, period)
    v = vals[-1]
    return float(v) if not np.isnan(v) else 50.0


def _bb_position(ohlcv: OHLCVSeries, spot: float) -> float:
    """Return 0.0=lower band, 0.5=mid, 1.0=upper band (linearly interpolated)."""
    if len(ohlcv) < 21:
        return 0.5
    _, upper, lower, _ = bollinger_bands(ohlcv.closes, 20, 2.0)
    u = upper[-1]
    l = lower[-1]
    if np.isnan(u) or np.isnan(l) or u == l:
        return 0.5
    return float(max(0.0, min(1.0, (spot - l) / (u - l))))


def _find_sr_levels(
    ohlcv: OHLCVSeries,
    spot: float,
    lookback: int = 5,
) -> tuple[Optional[float], Optional[float]]:
    """Find nearest support and resistance from recent pivots."""
    if len(ohlcv) < 20:
        return None, None

    pivot_h = pivot_highs(ohlcv.highs, lookback)
    pivot_l = pivot_lows(ohlcv.lows, lookback)

    # Resistances: pivot highs above spot
    resistances = sorted(
        [ohlcv.highs[i] for i, v in enumerate(pivot_h) if v and ohlcv.highs[i] > spot],
        key=lambda x: abs(x - spot),
    )
    supports = sorted(
        [ohlcv.lows[i] for i, v in enumerate(pivot_l) if v and ohlcv.lows[i] < spot],
        key=lambda x: abs(x - spot),
    )

    return (supports[0] if supports else None, resistances[0] if resistances else None)


def _determine_composite_bias(
    bias_1h: str, score_1h: float,
    bias_4h: str, score_4h: float,
    bias_1d: str, score_1d: float,
) -> tuple[str, float]:
    """Weight 1h:4h:1d = 2:3:5 to get composite directional bias."""
    weights = {"1h": 2.0, "4h": 3.0, "1d": 5.0}
    total_w = sum(weights.values())

    bull_score = 0.0
    bear_score = 0.0

    for bias, score, tf in [
        (bias_1h, score_1h, "1h"),
        (bias_4h, score_4h, "4h"),
        (bias_1d, score_1d, "1d"),
    ]:
        w = weights[tf] / total_w
        if bias == "BULLISH":
            bull_score += score * w
        elif bias == "BEARISH":
            bear_score += score * w

    if bull_score > bear_score and bull_score > 0.3:
        return "BULLISH", bull_score
    elif bear_score > bull_score and bear_score > 0.3:
        return "BEARISH", bear_score
    else:
        return "NEUTRAL", max(bull_score, bear_score)
