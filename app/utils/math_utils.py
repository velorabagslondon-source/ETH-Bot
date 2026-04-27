"""
app/utils/math_utils.py

Mathematical and statistical utilities for the ETH Deribit Options Signal Bot.

All functions operate on numpy arrays or pandas Series for performance.
No TA-Lib dependency. All indicators implemented from first principles.

Functions provided:
  Volatility:
    - parkinson_volatility()        : Parkinson high-low RV estimator
    - close_to_close_volatility()   : Standard log-return RV
    - annualize_volatility()        : Annualize from daily vol

  Technical:
    - ema()                         : Exponential moving average
    - atr()                         : Average True Range (Wilder smoothing)
    - bollinger_bands()             : Bollinger Bands (mid, upper, lower, width)
    - rsi()                         : Relative Strength Index
    - pivot_highs() / pivot_lows()  : Swing pivot detection

  Statistical:
    - percentile_rank()             : Rolling percentile rank (for IV rank)
    - rolling_zscore()              : Rolling z-score
    - rolling_percentile()          : Rolling percentile value

  Options math:
    - expected_move_1sd()           : Implied 1-SD move to expiry
    - expected_move_range()         : (low, high) 1-SD range
    - moneyness()                   : Strike / spot
    - mid_price()                   : (bid + ask) / 2
    - spread_pct_mid()              : (ask - bid) / mid_price
    - approximate_delta_strike()    : Find strike closest to target delta

  Utility:
    - safe_divide()                 : Division with fallback for zero denominator
    - clip_score()                  : Clamp a score to [0, max_pts]
    - normalize_to_range()          : Linear normalisation to [0, 1]
"""

from __future__ import annotations

import math
from typing import Optional, Tuple

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TRADING_DAYS_PER_YEAR: int = 365   # Crypto: 365 calendar days (no market close)
_LOG2: float = math.log(2)         # Pre-computed ln(2) for Parkinson estimator


# ---------------------------------------------------------------------------
# Volatility estimators
# ---------------------------------------------------------------------------


def parkinson_volatility(
    highs: np.ndarray | pd.Series,
    lows: np.ndarray | pd.Series,
    lookback: int = 20,
    annualize: bool = True,
) -> float:
    """
    Parkinson high-low volatility estimator.

    More efficient than close-to-close for assets that trend intraday.
    Appropriate for crypto where gaps are rare.

    Formula:
        sigma = sqrt( (1 / (4 * ln(2) * N)) * sum( ln(H_i / L_i)^2 ) )

    Args:
        highs:     Array of high prices (must align with lows).
        lows:      Array of low prices.
        lookback:  Number of bars to use.
        annualize: If True, multiply by sqrt(TRADING_DAYS_PER_YEAR).

    Returns:
        Volatility as a decimal (e.g. 0.72 = 72% annualised).
        Returns np.nan if insufficient data.
    """
    h = np.asarray(highs, dtype=float)
    l = np.asarray(lows, dtype=float)

    if len(h) < lookback or len(l) < lookback:
        return np.nan

    h = h[-lookback:]
    l = l[-lookback:]

    # Guard against zero or negative lows
    valid = (h > 0) & (l > 0) & (h >= l)
    if valid.sum() < max(5, lookback // 2):
        return np.nan

    log_hl_sq = np.log(h[valid] / l[valid]) ** 2
    daily_var = log_hl_sq.mean() / (4.0 * _LOG2)
    daily_vol = math.sqrt(daily_var)

    if annualize:
        return daily_vol * math.sqrt(TRADING_DAYS_PER_YEAR)
    return daily_vol


def close_to_close_volatility(
    closes: np.ndarray | pd.Series,
    lookback: int = 20,
    annualize: bool = True,
) -> float:
    """
    Standard close-to-close log-return volatility.

    Args:
        closes:    Array of close prices.
        lookback:  Number of bars to use.
        annualize: Multiply by sqrt(TRADING_DAYS_PER_YEAR) if True.

    Returns:
        Volatility as a decimal. Returns np.nan if insufficient data.
    """
    c = np.asarray(closes, dtype=float)
    if len(c) < lookback + 1:
        return np.nan

    c = c[-(lookback + 1):]
    log_returns = np.diff(np.log(c))
    daily_vol = float(np.std(log_returns, ddof=1))

    if annualize:
        return daily_vol * math.sqrt(TRADING_DAYS_PER_YEAR)
    return daily_vol


def annualize_volatility(daily_vol: float, trading_days: int = TRADING_DAYS_PER_YEAR) -> float:
    """Annualise a daily volatility figure."""
    return daily_vol * math.sqrt(trading_days)


# ---------------------------------------------------------------------------
# Technical indicators
# ---------------------------------------------------------------------------


def ema(
    values: np.ndarray | pd.Series,
    period: int,
    as_series: bool = False,
) -> np.ndarray | pd.Series:
    """
    Exponential Moving Average using pandas ewm (span convention).

    Args:
        values:    Input array or Series.
        period:    Span (window) for EMA.
        as_series: If True, return a pandas Series; else numpy array.

    Returns:
        EMA values, same length as input.
    """
    s = pd.Series(np.asarray(values, dtype=float))
    result = s.ewm(span=period, adjust=False).mean()
    return result if as_series else result.to_numpy()


def atr(
    highs: np.ndarray | pd.Series,
    lows: np.ndarray | pd.Series,
    closes: np.ndarray | pd.Series,
    period: int = 14,
) -> np.ndarray:
    """
    Average True Range using Wilder's smoothing (equivalent to EMA with span=2*period-1).

    True Range = max(H-L, |H-Cprev|, |L-Cprev|)

    Args:
        highs, lows, closes: Price arrays of equal length.
        period:               ATR lookback.

    Returns:
        ATR array, same length as input (first value is NaN).
    """
    h = np.asarray(highs, dtype=float)
    l = np.asarray(lows, dtype=float)
    c = np.asarray(closes, dtype=float)

    n = len(h)
    tr = np.empty(n)
    tr[0] = h[0] - l[0]

    for i in range(1, n):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))

    # Wilder smoothing = EMA with alpha = 1/period
    atr_vals = pd.Series(tr).ewm(alpha=1.0 / period, adjust=False).mean()
    return atr_vals.to_numpy()


def bollinger_bands(
    closes: np.ndarray | pd.Series,
    period: int = 20,
    num_std: float = 2.0,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """
    Bollinger Bands.

    Args:
        closes:  Close price array.
        period:  SMA lookback.
        num_std: Number of standard deviations for band width.

    Returns:
        Tuple of (mid, upper, lower, width) numpy arrays.
        width = (upper - lower) / mid  (normalised band width)
        First `period-1` values are NaN.
    """
    c = pd.Series(np.asarray(closes, dtype=float))
    mid = c.rolling(period).mean()
    std = c.rolling(period).std(ddof=0)
    upper = mid + num_std * std
    lower = mid - num_std * std
    width = (upper - lower) / mid.replace(0, np.nan)

    return (
        mid.to_numpy(),
        upper.to_numpy(),
        lower.to_numpy(),
        width.to_numpy(),
    )


def rsi(
    closes: np.ndarray | pd.Series,
    period: int = 14,
) -> np.ndarray:
    """
    Relative Strength Index (Wilder's method).

    Args:
        closes: Close price array.
        period: RSI lookback.

    Returns:
        RSI array [0, 100]. First `period` values are NaN.
    """
    c = np.asarray(closes, dtype=float)
    delta = np.diff(c)

    gains = np.where(delta > 0, delta, 0.0)
    losses = np.where(delta < 0, -delta, 0.0)

    gains_s = pd.Series(gains).ewm(alpha=1.0 / period, adjust=False).mean()
    losses_s = pd.Series(losses).ewm(alpha=1.0 / period, adjust=False).mean()

    rs = gains_s / losses_s.replace(0, np.nan)
    rsi_vals = 100.0 - (100.0 / (1.0 + rs))

    # Pad to original length
    result = np.full(len(c), np.nan)
    result[1:] = rsi_vals.to_numpy()
    return result


# ---------------------------------------------------------------------------
# Pivot detection
# ---------------------------------------------------------------------------


def pivot_highs(
    highs: np.ndarray | pd.Series,
    lookback: int = 5,
) -> np.ndarray:
    """
    Detect swing pivot highs.

    A pivot high at index i exists if highs[i] is the maximum
    in the window [i - lookback, i + lookback].

    Args:
        highs:    Array of high prices.
        lookback: Number of bars on each side to check.

    Returns:
        Boolean array, True at each pivot high index.
    """
    h = np.asarray(highs, dtype=float)
    n = len(h)
    is_pivot = np.zeros(n, dtype=bool)

    for i in range(lookback, n - lookback):
        window = h[i - lookback: i + lookback + 1]
        if h[i] == window.max() and (window == h[i]).sum() == 1:
            is_pivot[i] = True

    return is_pivot


def pivot_lows(
    lows: np.ndarray | pd.Series,
    lookback: int = 5,
) -> np.ndarray:
    """
    Detect swing pivot lows.

    A pivot low at index i exists if lows[i] is the minimum
    in the window [i - lookback, i + lookback].
    """
    l = np.asarray(lows, dtype=float)
    n = len(l)
    is_pivot = np.zeros(n, dtype=bool)

    for i in range(lookback, n - lookback):
        window = l[i - lookback: i + lookback + 1]
        if l[i] == window.min() and (window == l[i]).sum() == 1:
            is_pivot[i] = True

    return is_pivot


def get_recent_pivot_highs(
    highs: np.ndarray | pd.Series,
    closes: np.ndarray | pd.Series,
    lookback: int = 5,
    n_recent: int = 3,
) -> list[float]:
    """
    Return the most recent `n_recent` pivot high price levels.
    Useful for support/resistance detection in Stage 3.
    """
    h = np.asarray(highs, dtype=float)
    c = np.asarray(closes, dtype=float)
    mask = pivot_highs(h, lookback)
    levels = c[mask]
    return list(levels[-n_recent:]) if len(levels) >= 1 else []


def get_recent_pivot_lows(
    lows: np.ndarray | pd.Series,
    closes: np.ndarray | pd.Series,
    lookback: int = 5,
    n_recent: int = 3,
) -> list[float]:
    """
    Return the most recent `n_recent` pivot low price levels.
    """
    l = np.asarray(lows, dtype=float)
    c = np.asarray(closes, dtype=float)
    mask = pivot_lows(l, lookback)
    levels = c[mask]
    return list(levels[-n_recent:]) if len(levels) >= 1 else []


def nearest_support(
    pivot_lows_prices: list[float],
    current_price: float,
) -> Optional[float]:
    """
    Return the nearest support level below current_price.
    Returns None if no pivot lows exist below current price.
    """
    candidates = [p for p in pivot_lows_prices if p < current_price]
    return max(candidates) if candidates else None


def nearest_resistance(
    pivot_highs_prices: list[float],
    current_price: float,
) -> Optional[float]:
    """
    Return the nearest resistance level above current_price.
    Returns None if no pivot highs exist above current price.
    """
    candidates = [p for p in pivot_highs_prices if p > current_price]
    return min(candidates) if candidates else None


def price_proximity_pct(price: float, level: Optional[float]) -> Optional[float]:
    """
    Return distance from price to a level as percentage of price.
    Returns None if level is None.
    """
    if level is None or price <= 0:
        return None
    return abs(price - level) / price * 100.0


# ---------------------------------------------------------------------------
# Statistical / rolling helpers
# ---------------------------------------------------------------------------


def percentile_rank(
    series: np.ndarray | pd.Series,
    lookback: int,
) -> float:
    """
    Compute the percentile rank of the last value in `series`
    within the rolling window of length `lookback`.

    This is the core function for DVOL IV rank computation.

    Returns:
        Float in [0.0, 100.0]. Returns np.nan if insufficient data.

    Example:
        dvol_series = [..., 72.5]  # last value is current DVOL
        rank = percentile_rank(dvol_series, lookback=30)
        # → 65.0 means current DVOL is at 65th percentile of last 30 readings
    """
    arr = np.asarray(series, dtype=float)
    if len(arr) < lookback:
        return np.nan

    window = arr[-lookback:]
    current = window[-1]

    if np.isnan(current):
        return np.nan

    rank = float(np.sum(window <= current)) / float(lookback) * 100.0
    return rank


def rolling_zscore(
    series: np.ndarray | pd.Series,
    lookback: int,
) -> float:
    """
    Compute the z-score of the last value in `series`
    relative to the rolling window mean and std.

    Used for skew z-score computation in Stage 2.

    Returns:
        Z-score float. Returns np.nan if insufficient data or zero std.
    """
    arr = np.asarray(series, dtype=float)
    if len(arr) < lookback:
        return np.nan

    window = arr[-lookback:]
    current = window[-1]
    mean = float(np.nanmean(window[:-1]))  # exclude current from mean
    std = float(np.nanstd(window[:-1], ddof=1))

    if std < 1e-10:
        return np.nan

    return (current - mean) / std


def rolling_percentile(
    series: np.ndarray | pd.Series,
    lookback: int,
    pct: float,
) -> float:
    """
    Compute a specific percentile of the last `lookback` values.

    Args:
        series:   Input array.
        lookback: Window length.
        pct:      Percentile in [0, 100].

    Returns:
        Percentile value. Returns np.nan if insufficient data.
    """
    arr = np.asarray(series, dtype=float)
    if len(arr) < lookback:
        return np.nan
    return float(np.nanpercentile(arr[-lookback:], pct))


def rolling_mean(
    series: np.ndarray | pd.Series,
    lookback: int,
) -> float:
    """Return the mean of the last `lookback` values."""
    arr = np.asarray(series, dtype=float)
    if len(arr) < lookback:
        return float(np.nanmean(arr)) if len(arr) > 0 else np.nan
    return float(np.nanmean(arr[-lookback:]))


def rolling_std(
    series: np.ndarray | pd.Series,
    lookback: int,
    ddof: int = 1,
) -> float:
    """Return the std of the last `lookback` values."""
    arr = np.asarray(series, dtype=float)
    if len(arr) < lookback:
        return np.nan
    return float(np.nanstd(arr[-lookback:], ddof=ddof))


# ---------------------------------------------------------------------------
# Options math
# ---------------------------------------------------------------------------


def expected_move_1sd(
    spot: float,
    iv_decimal: float,
    dte: float,
) -> float:
    """
    Compute the 1-standard-deviation expected move to expiry.

    Formula: spot × IV × sqrt(DTE / 365)

    Args:
        spot:       Current ETH spot price in USD.
        iv_decimal: Implied volatility as a decimal (e.g. 0.70 for 70%).
        dte:        Days to expiry (fractional).

    Returns:
        Expected move in USD (absolute value).

    Example:
        expected_move_1sd(3000, 0.70, 14) → ~411.0
    """
    if spot <= 0 or iv_decimal <= 0 or dte <= 0:
        return 0.0
    return spot * iv_decimal * math.sqrt(dte / TRADING_DAYS_PER_YEAR)


def expected_move_range(
    spot: float,
    iv_decimal: float,
    dte: float,
    n_sd: float = 1.0,
) -> Tuple[float, float]:
    """
    Return (low, high) price range for N standard deviations.

    Args:
        spot, iv_decimal, dte: Same as expected_move_1sd().
        n_sd: Number of standard deviations (default 1.0).

    Returns:
        (range_low, range_high) in USD.
    """
    move = expected_move_1sd(spot, iv_decimal, dte) * n_sd
    return (spot - move, spot + move)


def expected_move_pct(
    iv_decimal: float,
    dte: float,
) -> float:
    """
    Return expected move as a percentage of spot.
    Spot-independent for quick comparisons.
    """
    if iv_decimal <= 0 or dte <= 0:
        return 0.0
    return iv_decimal * math.sqrt(dte / TRADING_DAYS_PER_YEAR) * 100.0


def moneyness(strike: float, spot: float) -> float:
    """
    Compute option moneyness: strike / spot.

    Values:
        < 1.0 → OTM for calls, ITM for puts (below spot)
        = 1.0 → ATM
        > 1.0 → ITM for calls, OTM for puts (above spot)
    """
    if spot <= 0:
        return np.nan
    return strike / spot


def mid_price(bid: float, ask: float) -> float:
    """Compute mid-market price: (bid + ask) / 2."""
    return (bid + ask) / 2.0


def spread_pct_mid(bid: float, ask: float) -> float:
    """
    Compute bid-ask spread as a percentage of mid-price.

    This is the correct spread metric per the Phase 1 architecture:
    spread relative to MID, not mark price.

    Returns:
        Spread percentage [0.0, ∞). Returns np.nan if mid == 0.
    """
    m = mid_price(bid, ask)
    if m <= 0:
        return np.nan
    return (ask - bid) / m


def approximate_delta_strike(
    options: list[dict],
    target_delta: float,
    option_type: str = "call",
) -> Optional[dict]:
    """
    Find the option contract with delta closest to `target_delta`.

    Args:
        options:      List of option dicts, each with 'delta' and 'strike' keys.
        target_delta: Target absolute delta value (e.g. 0.45).
        option_type:  "call" or "put" — used to handle sign convention.
                      Call deltas are positive, put deltas are negative.

    Returns:
        The option dict with the nearest delta, or None if list is empty.
    """
    if not options:
        return None

    def delta_distance(opt: dict) -> float:
        d = opt.get("delta", 0.0) or 0.0
        if option_type == "put":
            d = abs(d)   # put deltas are negative on Deribit
        return abs(d - target_delta)

    return min(options, key=delta_distance)


def bs_delta_approx(
    spot: float,
    strike: float,
    iv: float,
    dte_days: float,
    option_type: str = "call",
    rate: float = 0.0,
) -> float:
    """
    Approximate Black-Scholes delta (no scipy required).

    Used as a fallback when live Greeks are not available from Deribit.
    Not intended for pricing — only for strike selection heuristics.

    Args:
        spot:        Current spot price.
        strike:      Option strike.
        iv:          Implied volatility (decimal, e.g. 0.70).
        dte_days:    Days to expiry (fractional).
        option_type: "call" or "put".
        rate:        Risk-free rate (default 0.0 for crypto).

    Returns:
        Delta in [-1, 1].
    """
    if spot <= 0 or strike <= 0 or iv <= 0 or dte_days <= 0:
        return 0.0

    t = dte_days / TRADING_DAYS_PER_YEAR
    sqrt_t = math.sqrt(t)

    try:
        d1 = (math.log(spot / strike) + (rate + 0.5 * iv ** 2) * t) / (iv * sqrt_t)
    except (ValueError, ZeroDivisionError):
        return 0.0

    # Approximate N(d1) using a fast rational approximation
    def norm_cdf(x: float) -> float:
        # Abramowitz & Stegun approximation (7-term, accurate to 1e-7)
        if x < 0:
            return 1.0 - norm_cdf(-x)
        k = 1.0 / (1.0 + 0.2316419 * x)
        coeffs = (0.319381530, -0.356563782, 1.781477937, -1.821255978, 1.330274429)
        poly = sum(c * k ** (i + 1) for i, c in enumerate(coeffs))
        return 1.0 - (1.0 / math.sqrt(2 * math.pi)) * math.exp(-0.5 * x ** 2) * poly

    if option_type == "call":
        return norm_cdf(d1)
    else:
        return norm_cdf(d1) - 1.0


# ---------------------------------------------------------------------------
# Trend and momentum helpers (used by Stage 3 ETH Context Engine)
# ---------------------------------------------------------------------------


def ema_alignment_score(
    closes: np.ndarray | pd.Series,
    ema_periods: tuple[int, int, int] = (20, 50, 200),
) -> Tuple[float, str]:
    """
    Compute EMA alignment score and directional bias.

    Checks if: close > ema_fast > ema_mid > ema_slow (bullish)
    or:         close < ema_fast < ema_mid < ema_slow (bearish)

    Args:
        closes:      Close price array.
        ema_periods: (fast, mid, slow) EMA periods.

    Returns:
        (score, bias) where score ∈ [0.0, 1.0] and bias ∈ ["BULLISH","BEARISH","NEUTRAL"].
        score=1.0 → perfect alignment, score=0.0 → fully misaligned.
    """
    c = np.asarray(closes, dtype=float)
    fast_p, mid_p, slow_p = ema_periods

    min_len = slow_p + 10
    if len(c) < min_len:
        return 0.0, "NEUTRAL"

    ema_fast = float(ema(c, fast_p)[-1])
    ema_mid = float(ema(c, mid_p)[-1])
    ema_slow = float(ema(c, slow_p)[-1])
    current = float(c[-1])

    if any(math.isnan(x) for x in [ema_fast, ema_mid, ema_slow, current]):
        return 0.0, "NEUTRAL"

    # Score: count how many of 3 conditions are met for each direction
    bull_conditions = [
        current > ema_fast,
        ema_fast > ema_mid,
        ema_mid > ema_slow,
    ]
    bear_conditions = [
        current < ema_fast,
        ema_fast < ema_mid,
        ema_mid < ema_slow,
    ]

    bull_score = sum(bull_conditions) / 3.0
    bear_score = sum(bear_conditions) / 3.0

    if bull_score > bear_score:
        return bull_score, "BULLISH"
    elif bear_score > bull_score:
        return bear_score, "BEARISH"
    else:
        return 0.0, "NEUTRAL"


def price_momentum_pct(
    closes: np.ndarray | pd.Series,
    lookback: int = 1,
) -> float:
    """
    Compute percentage price change over `lookback` bars.

    Args:
        closes:   Close price array.
        lookback: Number of bars to look back.

    Returns:
        Percentage change (e.g. 2.5 = +2.5%). Returns np.nan if insufficient data.
    """
    c = np.asarray(closes, dtype=float)
    if len(c) < lookback + 1:
        return np.nan
    prev = c[-(lookback + 1)]
    curr = c[-1]
    if prev <= 0:
        return np.nan
    return (curr - prev) / prev * 100.0


def is_doji_candle(
    open_: float,
    close_: float,
    high: float,
    low: float,
    body_pct_threshold: float = 0.10,
) -> bool:
    """
    Detect a doji-like candle (indecisive bar with tiny body).

    A candle is considered a doji if its body is less than
    `body_pct_threshold` of its total range.

    Used by the entry timing engine to reject momentum_continuation
    entry on indecisive bars.
    """
    total_range = abs(high - low)
    if total_range < 1e-10:
        return True   # zero-range bar = doji
    body = abs(close_ - open_)
    return body / total_range < body_pct_threshold


def is_long_wick_reversal(
    open_: float,
    close_: float,
    high: float,
    low: float,
    wick_body_ratio: float = 2.5,
) -> bool:
    """
    Detect a long-wick reversal candle (hammer / shooting star).

    Returns True if the longest wick is at least `wick_body_ratio` times
    the body size. Used to reject momentum entries on potential reversal bars.
    """
    body = abs(close_ - open_)
    if body < 1e-10:
        return True  # doji is also a reversal signal

    upper_wick = high - max(open_, close_)
    lower_wick = min(open_, close_) - low
    longest_wick = max(upper_wick, lower_wick)

    return longest_wick >= wick_body_ratio * body


# ---------------------------------------------------------------------------
# General utilities
# ---------------------------------------------------------------------------


def safe_divide(
    numerator: float,
    denominator: float,
    fallback: float = 0.0,
) -> float:
    """
    Division with a fallback for zero or near-zero denominator.

    Args:
        numerator:   Dividend.
        denominator: Divisor.
        fallback:    Value returned when denominator is effectively 0.

    Returns:
        Result of numerator / denominator, or fallback.
    """
    if abs(denominator) < 1e-12:
        return fallback
    return numerator / denominator


def clip_score(score: float, max_pts: float, min_pts: float = 0.0) -> float:
    """
    Clamp a raw score component to [min_pts, max_pts].

    All scoring components must pass through this to ensure no
    component can exceed its allocated weight.

    Args:
        score:   Raw computed score.
        max_pts: Maximum allowed (from ScoringWeights).
        min_pts: Minimum allowed (default 0.0).

    Returns:
        Clamped float.
    """
    return float(max(min_pts, min(max_pts, score)))


def normalize_to_range(
    value: float,
    min_val: float,
    max_val: float,
    clamp: bool = True,
) -> float:
    """
    Linearly normalize a value to [0.0, 1.0].

    Args:
        value:   The value to normalize.
        min_val: Lower bound of source range.
        max_val: Upper bound of source range.
        clamp:   If True, clamp output to [0.0, 1.0].

    Returns:
        Normalized value. Returns 0.0 if min_val == max_val.
    """
    span = max_val - min_val
    if abs(span) < 1e-12:
        return 0.0
    result = (value - min_val) / span
    if clamp:
        return float(max(0.0, min(1.0, result)))
    return float(result)


def weighted_sum(
    components: dict[str, float],
    weights: dict[str, float],
) -> float:
    """
    Compute a weighted sum of score components.

    Args:
        components: Dict of component_name → raw score (in [0, max_pts]).
        weights:    Dict of component_name → max_pts (from ScoringWeights).

    Returns:
        Total score. Components missing from weights are skipped.

    Note:
        Each component score is assumed to already be in [0, max_pts].
        This function simply sums them — the scoring engine clips each
        component before calling this.
    """
    total = 0.0
    for name, score in components.items():
        if name in weights:
            total += score
    return total


def profit_factor(
    gains: list[float],
    losses: list[float],
) -> float:
    """
    Compute profit factor: sum(gross wins) / sum(gross losses).

    Args:
        gains:  List of positive PnL values (wins).
        losses: List of negative PnL values (losses, as negative floats or abs values).

    Returns:
        Profit factor. Returns 0.0 if no losses. Returns inf if no gains and no losses.
    """
    gross_win = sum(abs(g) for g in gains if g > 0)
    gross_loss = sum(abs(l) for l in losses if l < 0)
    if gross_loss < 1e-10:
        return float("inf") if gross_win > 0 else 0.0
    return gross_win / gross_loss


def max_drawdown(pnl_series: list[float] | np.ndarray) -> float:
    """
    Compute maximum drawdown from a cumulative PnL series.

    Args:
        pnl_series: List of individual trade PnL values (not cumulative).

    Returns:
        Maximum drawdown as a positive float (e.g. 0.25 = 25% drawdown).
        Returns 0.0 if series is empty or always positive.
    """
    arr = np.asarray(pnl_series, dtype=float)
    if len(arr) == 0:
        return 0.0

    cumulative = np.cumsum(arr)
    running_max = np.maximum.accumulate(cumulative)
    drawdowns = running_max - cumulative
    return float(np.max(drawdowns))
