"""
app/engine/premium_f1_momentum_confluence.py

PREMIUM FEATURE 1: Aggressive Multi-Timeframe Momentum Confluence Engine

Boosts signal frequency and accuracy by detecting momentum confluence
across 1h, 4h, and 1d timeframes using RSI, MACD, and Stochastic oscillators.

When all three timeframes agree, this engine outputs a strong directional boost
that raises signal scores and unlocks otherwise-filtered candidates.

Key behaviors:
  - Computes MACD (12/26/9) on 1h, 4h, and 1d closes
  - Computes Stochastic K%D on each timeframe
  - Issues a confluence_score in [0, 1]
  - If confluence_score >= HIGH_CONFLUENCE_THRESHOLD → aggressively loosens
    the per-candidate scoring floor (boosts directional_edge score)
  - Tracks momentum acceleration (second derivative of RSI) for early signals
  - Issues a momentum_burst flag when RSI is accelerating fast in one direction
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np

from app.logger import get_logger

log = get_logger("premium_momentum_confluence")

HIGH_CONFLUENCE_THRESHOLD = 0.72
BURST_ACCELERATION_THRESHOLD = 4.0   # RSI units per 5 candles


@dataclass
class MomentumConfluenceResult:
    confluence_score: float          # 0.0–1.0: how aligned TFs are
    dominant_direction: str          # BULLISH / BEARISH / MIXED
    macd_signals: dict               # per-tf MACD histogram sign & magnitude
    stoch_signals: dict              # per-tf stochastic cross status
    rsi_acceleration_1h: float       # RSI delta over last 5 candles on 1h
    momentum_burst: bool             # True if RSI is accelerating hard
    score_boost: float               # extra pts to add to directional_edge
    notes: List[str] = field(default_factory=list)


def _macd(closes: np.ndarray, fast: int = 12, slow: int = 26, signal: int = 9) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute MACD line, signal line, and histogram."""
    def _ema(arr: np.ndarray, period: int) -> np.ndarray:
        alpha = 2.0 / (period + 1)
        out = np.zeros_like(arr, dtype=float)
        out[0] = arr[0]
        for i in range(1, len(arr)):
            out[i] = alpha * arr[i] + (1 - alpha) * out[i - 1]
        return out

    if len(closes) < slow + signal:
        z = np.zeros(len(closes))
        return z, z, z

    fast_ema = _ema(closes, fast)
    slow_ema = _ema(closes, slow)
    macd_line = fast_ema - slow_ema
    signal_line = _ema(macd_line, signal)
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def _stochastic(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray,
                k_period: int = 14, d_period: int = 3) -> Tuple[float, float]:
    """Compute current %K and %D values."""
    if len(closes) < k_period:
        return 50.0, 50.0
    recent_high = np.max(highs[-k_period:])
    recent_low = np.min(lows[-k_period:])
    if recent_high == recent_low:
        return 50.0, 50.0
    k = 100 * (closes[-1] - recent_low) / (recent_high - recent_low)
    # D is simple MA of last d_period K values
    k_values = []
    for i in range(d_period):
        idx = -(d_period - i)
        h = np.max(highs[idx - k_period: idx] if idx - k_period >= 0 else highs[:k_period])
        l = np.min(lows[idx - k_period: idx] if idx - k_period >= 0 else lows[:k_period])
        c = closes[idx - 1]
        if h != l:
            k_values.append(100 * (c - l) / (h - l))
        else:
            k_values.append(50.0)
    d = float(np.mean(k_values))
    return k, d


def _rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    if len(closes) < period + 1:
        return np.full(len(closes), 50.0)
    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = np.mean(gains[:period])
    avg_loss = np.mean(losses[:period])
    rsi_vals = [50.0] * (period + 1)
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss == 0:
            rsi_vals.append(100.0)
        else:
            rs = avg_gain / avg_loss
            rsi_vals.append(100 - 100 / (1 + rs))
    return np.array(rsi_vals)


def _tf_direction_from_macd_hist(histogram: np.ndarray) -> Tuple[str, float]:
    """Return (direction, magnitude) from last MACD histogram value."""
    if len(histogram) == 0:
        return "NEUTRAL", 0.0
    last = histogram[-1]
    prev = histogram[-2] if len(histogram) >= 2 else 0.0
    if last > 0 and last > prev:
        return "BULLISH", float(abs(last))
    elif last < 0 and last < prev:
        return "BEARISH", float(abs(last))
    elif last > 0:
        return "BULLISH_WEAKENING", float(abs(last))
    elif last < 0:
        return "BEARISH_WEAKENING", float(abs(last))
    return "NEUTRAL", 0.0


def _stoch_cross(k: float, d: float, prev_k: float, prev_d: float) -> str:
    """Detect bullish or bearish stochastic crossover."""
    if prev_k <= prev_d and k > d and k < 80:
        return "BULLISH_CROSS"
    elif prev_k >= prev_d and k < d and k > 20:
        return "BEARISH_CROSS"
    elif k > 80:
        return "OVERBOUGHT"
    elif k < 20:
        return "OVERSOLD"
    return "NEUTRAL"


def run(
    ohlcv_1h: Optional[List],
    ohlcv_4h: Optional[List],
    ohlcv_1d: Optional[List],
) -> MomentumConfluenceResult:
    """
    Run multi-timeframe momentum confluence analysis.

    Args:
        ohlcv_1h/4h/1d: Lists of [timestamp, open, high, low, close, volume]

    Returns:
        MomentumConfluenceResult with confluence score and score boost.
    """
    notes: List[str] = []

    def _extract(ohlcv):
        if not ohlcv or len(ohlcv) < 30:
            return None, None, None, None
        arr = np.array(ohlcv, dtype=float)
        highs = arr[:, 2]
        lows = arr[:, 3]
        closes = arr[:, 4]
        return arr, highs, lows, closes

    # ── Per-TF analysis ────────────────────────────────────────────────────
    tf_directions = []
    macd_signals = {}
    stoch_signals = {}

    for tf_name, ohlcv in [("1h", ohlcv_1h), ("4h", ohlcv_4h), ("1d", ohlcv_1d)]:
        arr, highs, lows, closes = _extract(ohlcv)
        if closes is None:
            tf_directions.append("NEUTRAL")
            macd_signals[tf_name] = {"direction": "NEUTRAL", "magnitude": 0.0}
            stoch_signals[tf_name] = "NEUTRAL"
            continue

        _, _, hist = _macd(closes)
        direction, magnitude = _tf_direction_from_macd_hist(hist)
        macd_signals[tf_name] = {"direction": direction, "magnitude": round(magnitude, 6)}

        # Stochastic
        k, d = _stochastic(highs, lows, closes)
        if len(closes) >= 2:
            k_prev, d_prev = _stochastic(highs[:-1], lows[:-1], closes[:-1])
        else:
            k_prev, d_prev = k, d
        stoch_status = _stoch_cross(k, d, k_prev, d_prev)
        stoch_signals[tf_name] = stoch_status

        # Net direction for confluence
        is_bullish = (
            ("BULLISH" in direction and "WEAKENING" not in direction)
            or stoch_status in ("BULLISH_CROSS", "OVERSOLD")
        )
        is_bearish = (
            ("BEARISH" in direction and "WEAKENING" not in direction)
            or stoch_status in ("BEARISH_CROSS", "OVERBOUGHT")
        )
        if is_bullish:
            tf_directions.append("BULLISH")
        elif is_bearish:
            tf_directions.append("BEARISH")
        else:
            tf_directions.append("NEUTRAL")

    # ── RSI acceleration on 1h ─────────────────────────────────────────────
    rsi_acceleration = 0.0
    _, _, _, closes_1h = _extract(ohlcv_1h)
    if closes_1h is not None and len(closes_1h) >= 20:
        rsi_series = _rsi(closes_1h)
        if len(rsi_series) >= 6:
            rsi_acceleration = float(rsi_series[-1] - rsi_series[-6])

    momentum_burst = abs(rsi_acceleration) >= BURST_ACCELERATION_THRESHOLD

    # ── Confluence score ───────────────────────────────────────────────────
    bullish_count = tf_directions.count("BULLISH")
    bearish_count = tf_directions.count("BEARISH")
    total = len(tf_directions)

    if bullish_count == total:
        confluence_score = 1.0
        dominant_direction = "BULLISH"
        notes.append("full_bullish_tf_confluence")
    elif bearish_count == total:
        confluence_score = 1.0
        dominant_direction = "BEARISH"
        notes.append("full_bearish_tf_confluence")
    elif bullish_count == 2:
        confluence_score = 0.75
        dominant_direction = "BULLISH"
        notes.append("2of3_bullish_tf_confluence")
    elif bearish_count == 2:
        confluence_score = 0.75
        dominant_direction = "BEARISH"
        notes.append("2of3_bearish_tf_confluence")
    else:
        confluence_score = 0.30
        dominant_direction = "MIXED"
        notes.append("no_tf_confluence")

    if momentum_burst:
        direction_label = "bullish" if rsi_acceleration > 0 else "bearish"
        notes.append(f"rsi_momentum_burst_{direction_label}")
        confluence_score = min(1.0, confluence_score + 0.15)

    # ── Score boost calculation ────────────────────────────────────────────
    # Max boost: +6 pts to directional_edge when confluence is full
    if confluence_score >= HIGH_CONFLUENCE_THRESHOLD:
        score_boost = round(6.0 * confluence_score, 2)
        notes.append(f"high_confluence_boost_{score_boost}pts")
    elif confluence_score >= 0.50:
        score_boost = round(3.0 * confluence_score, 2)
    else:
        score_boost = 0.0

    log.info(
        "Momentum confluence computed",
        confluence=round(confluence_score, 3),
        direction=dominant_direction,
        burst=momentum_burst,
        boost=score_boost,
        tf_directions=tf_directions,
    )

    return MomentumConfluenceResult(
        confluence_score=round(confluence_score, 3),
        dominant_direction=dominant_direction,
        macd_signals=macd_signals,
        stoch_signals=stoch_signals,
        rsi_acceleration_1h=round(rsi_acceleration, 2),
        momentum_burst=momentum_burst,
        score_boost=score_boost,
        notes=notes,
    )
