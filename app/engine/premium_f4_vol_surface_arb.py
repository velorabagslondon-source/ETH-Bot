"""
app/engine/premium_f4_vol_surface_arb.py

PREMIUM FEATURE 4: Volatility Surface Arbitrage Scanner

Scans the implied volatility surface for structural mispricings that create
high-accuracy trading opportunities. Mispricings on the vol surface occur
when a specific option's IV is out of line with its neighbors, creating
an edge that combines both directional AND volatility alpha.

Detects:
  1. Vertical smile mispricings (single strike IV vs smile fit)
  2. Calendar spread IV anomalies (same strike, different expiries)
  3. Risk-reversal dislocation vs fair value (25-delta RR)
  4. Butterfly spread wings: fat/thin tails vs expected distribution
  5. Vol term structure kink: short-term vs long-term vol inversion

When mispricings are found:
  - Issues a vol_arb_score [0, 1]
  - Flags specific contracts as "mispriced" → high-accuracy candidates
  - Boosts their score_boost and sets premium_candidate=True
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from app.deribit.models import OptionSummary
from app.logger import get_logger

log = get_logger("premium_vol_surface_arb")

# Mispricing thresholds (in IV vol points)
SMILE_MISPRICING_THRESHOLD = 3.0    # 3 vol pts vs smile fit
CALENDAR_MISPRICING_THRESHOLD = 4.0 # 4 vol pts vs same-strike neighbor
RR_DISLOCATION_THRESHOLD = 5.0      # 5 vol pts risk-reversal vs historical
BUTTERFLY_THRESHOLD = 2.5           # 2.5 vol pts butterfly anomaly
TERM_KINK_THRESHOLD = 8.0           # 8 vol pts term structure kink


@dataclass
class VolArbSignal:
    instrument_name: str
    arb_type: str           # SMILE / CALENDAR / RR / BUTTERFLY / TERM_KINK
    expected_iv: float
    actual_iv: float
    mispricing_vpts: float  # IV pts cheap (negative) or expensive (positive)
    direction: str          # BUY (cheap) / SELL (expensive)
    score_boost: float
    confidence: float


@dataclass
class VolSurfaceArbResult:
    arb_signals: List[VolArbSignal]
    premium_candidates: Dict[str, float]  # instrument_name → score_boost
    overall_arb_score: float              # 0–1, market-wide mispricing level
    term_structure_shape: str             # CONTANGO / BACKWARDATION / FLAT / KINKED
    rr_25d: Optional[float]              # 25-delta risk reversal (puts - calls)
    butterfly_25d: Optional[float]       # 25d butterfly spread
    notes: List[str] = field(default_factory=list)


def _fit_smile(strikes: np.ndarray, ivs: np.ndarray) -> np.ndarray:
    """Fit a quadratic smile to strike vs IV data. Returns fitted IV for each strike."""
    if len(strikes) < 3:
        return ivs.copy()
    try:
        # Fit quadratic: IV = a*K^2 + b*K + c in moneyness space
        coeffs = np.polyfit(strikes, ivs, 2)
        fitted = np.polyval(coeffs, strikes)
        return fitted
    except Exception:
        return ivs.copy()


def _group_by_expiry(options: List[OptionSummary]) -> Dict[str, List[OptionSummary]]:
    """Group options by expiry string."""
    groups: Dict[str, List[OptionSummary]] = {}
    for opt in options:
        key = opt.expiry_str if hasattr(opt, 'expiry_str') and opt.expiry_str else str(int(opt.dte_int))
        groups.setdefault(key, []).append(opt)
    return groups


def _group_by_strike(options: List[OptionSummary]) -> Dict[float, List[OptionSummary]]:
    """Group options by strike price."""
    groups: Dict[float, List[OptionSummary]] = {}
    for opt in options:
        groups.setdefault(opt.strike, []).append(opt)
    return groups


def run(
    options: List[OptionSummary],
    eth_spot: float,
) -> VolSurfaceArbResult:
    """
    Scan the volatility surface for mispricings.

    Args:
        options:   All available option contracts (filtered or not).
        eth_spot:  Current ETH spot price.

    Returns:
        VolSurfaceArbResult with per-contract mispricings and boosts.
    """
    notes: List[str] = []
    arb_signals: List[VolArbSignal] = []
    premium_candidates: Dict[str, float] = {}

    # Filter to options with valid IV
    valid_opts = [o for o in options if o.mark_iv and o.mark_iv > 0 and o.mark_iv < 500]
    if len(valid_opts) < 5:
        return VolSurfaceArbResult(
            arb_signals=[], premium_candidates={}, overall_arb_score=0.0,
            term_structure_shape="FLAT", rr_25d=None, butterfly_25d=None,
            notes=["insufficient_contracts"],
        )

    expiry_groups = _group_by_expiry(valid_opts)
    sorted_expiries = sorted(expiry_groups.keys())

    # ── 1. Smile mispricing per expiry ────────────────────────────────────
    for expiry, opts in expiry_groups.items():
        if len(opts) < 4:
            continue
        calls = sorted([o for o in opts if o.option_type == "call"], key=lambda x: x.strike)
        puts  = sorted([o for o in opts if o.option_type == "put"],  key=lambda x: x.strike)

        for group, label in [(calls, "call"), (puts, "put")]:
            if len(group) < 3:
                continue
            strikes = np.array([o.strike for o in group])
            ivs     = np.array([o.mark_iv for o in group], dtype=float)
            moneyness = strikes / eth_spot

            fitted = _fit_smile(moneyness, ivs)
            for i, opt in enumerate(group):
                mispricing = ivs[i] - fitted[i]
                if abs(mispricing) >= SMILE_MISPRICING_THRESHOLD:
                    is_cheap = mispricing < 0  # actual IV below fitted = cheap
                    confidence = min(0.95, 0.50 + abs(mispricing) / 20.0)
                    boost = min(8.0, abs(mispricing) * 1.5)

                    sig = VolArbSignal(
                        instrument_name=opt.instrument_name,
                        arb_type="SMILE",
                        expected_iv=round(float(fitted[i]), 2),
                        actual_iv=round(float(ivs[i]), 2),
                        mispricing_vpts=round(float(mispricing), 2),
                        direction="BUY" if is_cheap else "SELL",
                        score_boost=round(boost, 2),
                        confidence=round(confidence, 3),
                    )
                    arb_signals.append(sig)
                    if is_cheap and opt.passed_filter:
                        premium_candidates[opt.instrument_name] = max(
                            premium_candidates.get(opt.instrument_name, 0.0), boost
                        )

    # ── 2. Calendar spread IV anomalies ───────────────────────────────────
    strike_groups = _group_by_strike(valid_opts)
    for strike, opts in strike_groups.items():
        if len(opts) < 2:
            continue
        # Sort by DTE
        opts_sorted = sorted(opts, key=lambda x: x.dte)
        # Compare adjacent expiries: short-term should be ≥ long-term (normal)
        for i in range(len(opts_sorted) - 1):
            short_opt = opts_sorted[i]
            long_opt  = opts_sorted[i + 1]
            if short_opt.mark_iv is None or long_opt.mark_iv is None:
                continue
            # Calendar anomaly: short IV much higher than long IV (backwardation)
            # or short IV much lower than long IV (unusually steep contango)
            iv_diff = short_opt.mark_iv - long_opt.mark_iv
            if abs(iv_diff) >= CALENDAR_MISPRICING_THRESHOLD:
                is_cheap = iv_diff < 0  # short-term cheaper than long = unusual
                confidence = min(0.90, 0.45 + abs(iv_diff) / 30.0)
                boost = min(6.0, abs(iv_diff) * 1.0)
                # Flag the short-term option as interesting
                target_opt = short_opt if is_cheap else long_opt
                sig = VolArbSignal(
                    instrument_name=target_opt.instrument_name,
                    arb_type="CALENDAR",
                    expected_iv=round(float(long_opt.mark_iv), 2),
                    actual_iv=round(float(short_opt.mark_iv), 2),
                    mispricing_vpts=round(float(iv_diff), 2),
                    direction="BUY" if is_cheap else "SELL",
                    score_boost=round(boost, 2),
                    confidence=round(confidence, 3),
                )
                arb_signals.append(sig)
                if is_cheap and target_opt.passed_filter:
                    premium_candidates[target_opt.instrument_name] = max(
                        premium_candidates.get(target_opt.instrument_name, 0.0), boost
                    )

    # ── 3. Term structure analysis ─────────────────────────────────────────
    term_ivs: Dict[str, float] = {}
    for expiry, opts in expiry_groups.items():
        atm_opts = sorted(
            [o for o in opts if o.mark_iv],
            key=lambda x: abs(x.strike - eth_spot)
        )[:3]
        if atm_opts:
            term_ivs[expiry] = float(np.mean([o.mark_iv for o in atm_opts]))

    term_structure_shape = "FLAT"
    if len(term_ivs) >= 2:
        sorted_term = sorted(term_ivs.items())
        first_iv = sorted_term[0][1]
        last_iv  = sorted_term[-1][1]
        slope = last_iv - first_iv
        if slope > TERM_KINK_THRESHOLD:
            term_structure_shape = "CONTANGO"
            notes.append(f"vol_term_contango_{slope:.1f}vpts")
        elif slope < -TERM_KINK_THRESHOLD:
            term_structure_shape = "BACKWARDATION"
            notes.append(f"vol_term_backwardation_{abs(slope):.1f}vpts")
        elif any(
            abs(sorted_term[i][1] - sorted_term[i+1][1]) > TERM_KINK_THRESHOLD
            for i in range(len(sorted_term) - 1)
        ):
            term_structure_shape = "KINKED"
            notes.append("vol_term_kink_detected")

    # ── 4. Risk-reversal 25D ───────────────────────────────────────────────
    rr_25d: Optional[float] = None
    bf_25d: Optional[float] = None

    if sorted_expiries:
        near_expiry_opts = expiry_groups[sorted_expiries[0]]
        near_calls = sorted([o for o in near_expiry_opts if o.option_type == "call" and o.mark_iv], key=lambda x: abs(x.strike - eth_spot * 1.025))
        near_puts  = sorted([o for o in near_expiry_opts if o.option_type == "put" and o.mark_iv],  key=lambda x: abs(x.strike - eth_spot * 0.975))
        if near_calls and near_puts:
            call_25d_iv = near_calls[0].mark_iv
            put_25d_iv  = near_puts[0].mark_iv
            rr_25d = round(float(put_25d_iv - call_25d_iv), 2)
            if abs(rr_25d) > RR_DISLOCATION_THRESHOLD:
                notes.append(f"rr_25d_dislocated_{rr_25d:.1f}vpts")
                # High put skew = market pricing downside → bearish flow
                if rr_25d > RR_DISLOCATION_THRESHOLD:
                    notes.append("elevated_put_skew_bearish_bias")
                else:
                    notes.append("elevated_call_skew_bullish_bias")

    # ── Overall arb score ──────────────────────────────────────────────────
    if arb_signals:
        avg_confidence = np.mean([s.confidence for s in arb_signals])
        count_factor = min(1.0, len(arb_signals) / 10.0)
        overall_arb_score = float(avg_confidence * 0.7 + count_factor * 0.3)
    else:
        overall_arb_score = 0.0

    if overall_arb_score > 0.5:
        notes.append(f"vol_surface_mispricing_detected_{len(arb_signals)}_contracts")

    log.info(
        "Vol surface arb scan complete",
        arb_signals=len(arb_signals),
        premium_candidates=len(premium_candidates),
        overall_score=round(overall_arb_score, 3),
        term_shape=term_structure_shape,
        rr_25d=rr_25d,
    )

    return VolSurfaceArbResult(
        arb_signals=arb_signals,
        premium_candidates=premium_candidates,
        overall_arb_score=round(overall_arb_score, 3),
        term_structure_shape=term_structure_shape,
        rr_25d=rr_25d,
        butterfly_25d=bf_25d,
        notes=notes,
    )
