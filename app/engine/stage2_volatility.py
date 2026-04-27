"""
app/engine/stage2_volatility.py

Stage 2: Volatility Analysis

For each filtered option candidate:
  - Compute IV/RV ratio
  - Classify volatility regime (cheap/fair/expensive/very_expensive)
  - Compute skew z-score
  - Detect term structure inversion
  - Assess DVOL rank context

Returns enriched VolatilityContext per candidate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from app.config import get_config
from app.deribit.models import MarketSnapshot, OptionSummary
from app.logger import get_stage_logger
from app.market_data.price_client import OHLCVSeries
from app.utils.math_utils import close_to_close_volatility, parkinson_volatility, rolling_zscore

log = get_stage_logger(2, "volatility")


@dataclass
class VolatilityContext:
    """Volatility analysis result for a candidate option."""
    instrument_name: str
    mark_iv: float
    realized_vol: float
    iv_rv_ratio: float
    vol_regime: str  # CHEAP / FAIR / EXPENSIVE / VERY_EXPENSIVE
    dvol_current: float
    dvol_rank_30d: float
    dvol_rank_90d: float
    skew_z_score: float
    term_inversion: bool
    vol_compression: bool
    vol_expansion: bool
    atm_iv: float
    put_call_skew: float  # positive = put skew (downside hedging demand)
    notes: List[str] = field(default_factory=list)


def run(
    snapshot: MarketSnapshot,
    candidates: List[OptionSummary],
) -> Dict[str, VolatilityContext]:
    """
    Run Stage 2 volatility analysis on filtered candidates.

    Args:
        snapshot:   Current MarketSnapshot with DVOL and price data.
        candidates: Filtered OptionSummary list from Stage 1.

    Returns:
        Dict mapping instrument_name → VolatilityContext.
    """
    cfg = get_config().vol
    log.info("Stage 2: Running volatility analysis", candidates=len(candidates))

    # Build price series from snapshot
    ohlcv_1d = OHLCVSeries(snapshot.eth_ohlcv_1d)
    ohlcv_1h = OHLCVSeries(snapshot.eth_ohlcv_1h)

    # Realized vol (Parkinson preferred for crypto)
    realized_vol = _compute_realized_vol(ohlcv_1d, cfg.realized_vol_lookback_days)
    log.debug("Realized vol computed", rv=round(realized_vol * 100, 2))

    # ATM IV from candidates
    spot = snapshot.eth_spot
    atm_iv = _compute_atm_iv_from_candidates(candidates, spot)
    put_call_skew = _compute_put_call_skew(candidates, spot)

    log.debug(
        "IV metrics",
        atm_iv=round(atm_iv * 100, 2) if atm_iv > 0 else "N/A",
        put_call_skew=round(put_call_skew, 2),
    )

    # DVOL snapshot metrics
    dvol_current = snapshot.dvol_current
    dvol_rank_30d = snapshot.dvol_rank_30d
    dvol_rank_90d = snapshot.dvol_rank_90d

    # Skew z-score: current skew vs historical distribution
    skew_z = _compute_skew_zscore(candidates, spot)

    # Term structure: check for inversion (near vol > far vol)
    term_inversion = _check_term_inversion(candidates, cfg.term_inversion_vol_pts)

    # Vol compression / expansion flags
    vol_compression = dvol_rank_30d < cfg.vol_compression_rank_max
    vol_expansion = dvol_rank_30d > cfg.vol_expansion_rank_min

    results: Dict[str, VolatilityContext] = {}
    for opt in candidates:
        iv = opt.mark_iv or atm_iv
        if iv <= 0:
            log.debug("Skipping candidate with zero IV", instrument=opt.instrument_name)
            continue

        iv_rv_ratio = iv / realized_vol if realized_vol > 0 else 1.0
        vol_regime = _classify_vol_regime(iv_rv_ratio, cfg)

        notes: List[str] = []
        if term_inversion:
            notes.append("term_inversion")
        if vol_compression:
            notes.append("vol_compression")
        if vol_expansion:
            notes.append("vol_expansion")

        results[opt.instrument_name] = VolatilityContext(
            instrument_name=opt.instrument_name,
            mark_iv=iv,
            realized_vol=realized_vol,
            iv_rv_ratio=iv_rv_ratio,
            vol_regime=vol_regime,
            dvol_current=dvol_current,
            dvol_rank_30d=dvol_rank_30d,
            dvol_rank_90d=dvol_rank_90d,
            skew_z_score=skew_z,
            term_inversion=term_inversion,
            vol_compression=vol_compression,
            vol_expansion=vol_expansion,
            atm_iv=atm_iv,
            put_call_skew=put_call_skew,
            notes=notes,
        )

    log.info("Stage 2: Volatility analysis complete", analyzed=len(results))
    return results


def _compute_realized_vol(ohlcv: OHLCVSeries, lookback: int) -> float:
    if len(ohlcv) < lookback:
        return 0.60  # Default 60% RV for ETH when insufficient data
    rv = parkinson_volatility(ohlcv.highs, ohlcv.lows, lookback, annualize=True)
    if np.isnan(rv):
        rv = close_to_close_volatility(ohlcv.closes, lookback, annualize=True)
    return max(rv, 0.01) if not np.isnan(rv) else 0.60


def _compute_atm_iv_from_candidates(
    candidates: List[OptionSummary],
    spot: float,
) -> float:
    if not candidates or spot <= 0:
        return 0.0
    near_atm = sorted(
        [c for c in candidates if c.mark_iv and c.mark_iv > 0],
        key=lambda c: abs(c.strike - spot),
    )[:8]
    ivs = [c.mark_iv for c in near_atm if c.mark_iv]
    return float(np.mean(ivs)) if ivs else 0.0


def _compute_put_call_skew(
    candidates: List[OptionSummary],
    spot: float,
    otm_pct: float = 0.05,
) -> float:
    """
    Compute 25-delta equivalent skew: avg put IV (0.95 strike) - avg call IV (1.05 strike).
    Positive = put premium (downside fear > upside greed).
    """
    low_bound = spot * (1.0 - otm_pct * 2)
    high_bound = spot * (1.0 + otm_pct * 2)

    put_ivs = [
        c.mark_iv for c in candidates
        if c.option_type == "put"
        and c.mark_iv
        and low_bound <= c.strike <= spot
    ]
    call_ivs = [
        c.mark_iv for c in candidates
        if c.option_type == "call"
        and c.mark_iv
        and spot <= c.strike <= high_bound
    ]

    avg_put = float(np.mean(put_ivs)) if put_ivs else 0.0
    avg_call = float(np.mean(call_ivs)) if call_ivs else 0.0

    return avg_put - avg_call


def _compute_skew_zscore(
    candidates: List[OptionSummary],
    spot: float,
) -> float:
    """Approximate skew z-score from current put-call differential vs neutral."""
    skew = _compute_put_call_skew(candidates, spot)
    # Rough normalization: typical ETH skew range is -5 to +10 vol pts
    # z-score approximated around neutral baseline of ~2.0
    return (skew - 2.0) / 3.0


def _check_term_inversion(
    candidates: List[OptionSummary],
    inversion_threshold: float,
) -> bool:
    """
    Detect term structure inversion: near-term IV significantly > far-term IV.
    """
    if len(candidates) < 4:
        return False

    near_term = sorted(candidates, key=lambda c: c.dte)[:len(candidates) // 3]
    far_term = sorted(candidates, key=lambda c: c.dte)[-(len(candidates) // 3):]

    near_ivs = [c.mark_iv for c in near_term if c.mark_iv and c.mark_iv > 0]
    far_ivs = [c.mark_iv for c in far_term if c.mark_iv and c.mark_iv > 0]

    if not near_ivs or not far_ivs:
        return False

    near_avg = float(np.mean(near_ivs))
    far_avg = float(np.mean(far_ivs))

    return (near_avg - far_avg) > inversion_threshold


def _classify_vol_regime(iv_rv_ratio: float, cfg) -> str:
    if iv_rv_ratio < cfg.iv_rv_ratio_cheap_threshold:
        return "CHEAP"
    elif iv_rv_ratio > cfg.iv_rv_ratio_very_expensive_threshold:
        return "VERY_EXPENSIVE"
    elif iv_rv_ratio > cfg.iv_rv_ratio_expensive_threshold:
        return "EXPENSIVE"
    else:
        return "FAIR"
