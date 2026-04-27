"""
app/engine/premium_f2_orderflow.py

PREMIUM FEATURE 2: Order Flow Imbalance & Delta Pressure Detector

Detects aggressive buying or selling pressure through options order flow
analysis to generate early, high-accuracy signals before price confirms.

Uses:
  - Bid/ask volume skew across calls vs puts (put-call volume ratio)
  - Delta-weighted open interest shift
  - Gamma exposure (GEX) estimation — when GEX flips sign, large moves follow
  - Vanna exposure: sensitivity of delta to IV changes
  - Net premium flow: whether traders are net buyers or sellers of premium

High imbalance → earlier signal entry, higher score boost.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from app.deribit.models import OptionSummary
from app.logger import get_logger

log = get_logger("premium_orderflow")

# Thresholds
GEX_FLIP_THRESHOLD = 0.0          # GEX sign change triggers alert
DELTA_PRESSURE_STRONG = 0.65      # net delta ratio > this = strong pressure
VANNA_THRESHOLD = 500.0           # USD notional vanna exposure
PCVR_BULLISH = 0.60               # put/call vol ratio < this = bullish pressure
PCVR_BEARISH = 1.40               # put/call vol ratio > this = bearish pressure


@dataclass
class OrderFlowResult:
    net_delta_pressure: float          # -1 to +1 (negative = bearish flow)
    gex_estimate_usd: float            # gamma exposure in USD
    gex_sign: str                      # POSITIVE / NEGATIVE
    vanna_exposure_usd: float          # vanna exposure in USD
    put_call_volume_ratio: float       # > 1 = bearish flow, < 1 = bullish
    net_premium_flow: str              # NET_BUYER / NET_SELLER / NEUTRAL
    flow_direction: str                # BULLISH / BEARISH / NEUTRAL
    flow_confidence: float             # 0.0–1.0
    score_boost: float                 # pts boost to add to oi_volume_confirmation
    aggressive_entry: bool             # True → signal should fire immediately
    notes: List[str] = field(default_factory=list)


def _black_scholes_delta(S: float, K: float, T: float, sigma: float, is_call: bool) -> float:
    """Approximate BSM delta using normal approximation."""
    if T <= 0 or sigma <= 0 or S <= 0 or K <= 0:
        return 0.5 if is_call else -0.5
    try:
        from math import log as mlog, sqrt, exp
        d1 = (mlog(S / K) + 0.5 * sigma ** 2 * T) / (sigma * sqrt(T))
        # Approximate N(d1) using logistic approximation
        nd1 = 1 / (1 + exp(-1.7 * d1))
        delta = nd1 if is_call else nd1 - 1.0
        return delta
    except Exception:
        return 0.5 if is_call else -0.5


def _black_scholes_gamma(S: float, K: float, T: float, sigma: float) -> float:
    """Approximate BSM gamma."""
    if T <= 0 or sigma <= 0 or S <= 0 or K <= 0:
        return 0.0
    try:
        from math import log as mlog, sqrt, exp, pi
        d1 = (mlog(S / K) + 0.5 * sigma ** 2 * T) / (sigma * sqrt(T))
        nd1_prime = exp(-0.5 * d1 ** 2) / sqrt(2 * pi)
        gamma = nd1_prime / (S * sigma * sqrt(T))
        return gamma
    except Exception:
        return 0.0


def run(
    options: List[OptionSummary],
    eth_spot: float,
) -> OrderFlowResult:
    """
    Analyze order flow across all option contracts.

    Args:
        options:   All OptionSummary objects (filtered and unfiltered).
        eth_spot:  Current ETH spot price.

    Returns:
        OrderFlowResult with flow direction and score boost.
    """
    notes: List[str] = []

    if not options or eth_spot <= 0:
        return OrderFlowResult(
            net_delta_pressure=0.0, gex_estimate_usd=0.0, gex_sign="NEUTRAL",
            vanna_exposure_usd=0.0, put_call_volume_ratio=1.0,
            net_premium_flow="NEUTRAL", flow_direction="NEUTRAL",
            flow_confidence=0.0, score_boost=0.0, aggressive_entry=False,
            notes=["no_data"],
        )

    # ── Per-contract Greek estimates ───────────────────────────────────────
    total_call_volume = 0.0
    total_put_volume = 0.0
    total_call_premium = 0.0
    total_put_premium = 0.0
    gex_sum = 0.0
    net_delta_sum = 0.0
    vanna_sum = 0.0
    total_oi = 0.0

    for opt in options:
        if opt.mark_iv is None or opt.mark_iv <= 0:
            continue
        S = eth_spot
        K = opt.strike
        T = max(opt.dte / 365.0, 1 / 365.0)
        sigma = opt.mark_iv / 100.0
        is_call = opt.option_type == "call"
        oi = opt.open_interest or 0.0
        vol = opt.volume_24h or 0.0
        mid = opt.mid_price or opt.mark_price or 0.0

        delta = _black_scholes_delta(S, K, T, sigma, is_call)
        gamma = _black_scholes_gamma(S, K, T, sigma)

        # GEX: dealer is short options → they are short gamma to clients
        # Positive GEX = dealers long gamma = spot-stabilizing
        # Negative GEX = dealers short gamma = spot-destabilizing (big moves)
        gex_contract = gamma * oi * S * S * 0.01  # per 1% move
        if is_call:
            gex_sum += gex_contract
        else:
            gex_sum -= gex_contract  # puts flip sign

        # Net delta pressure (volume-weighted)
        delta_pressure = delta * vol
        net_delta_sum += delta_pressure

        # Vanna (dDelta/dIV) approximation: proportional to d1 * gamma
        vanna_approx = gamma * 0.1 * oi * S  # simplified
        vanna_sum += abs(vanna_approx)

        # Volume flow
        if is_call:
            total_call_volume += vol
            total_call_premium += vol * mid
        else:
            total_put_volume += vol
            total_put_premium += vol * mid
        total_oi += oi

    # ── Aggregate metrics ──────────────────────────────────────────────────
    total_volume = total_call_volume + total_put_volume
    pcvr = (total_put_volume / total_call_volume) if total_call_volume > 0 else 1.0

    # Normalize delta pressure to [-1, +1]
    max_delta = max(abs(net_delta_sum), 1.0)
    net_delta = float(np.clip(net_delta_sum / max_delta, -1.0, 1.0))

    # Net premium flow: who is paying premium?
    net_premium = total_call_premium - total_put_premium
    if abs(net_premium) < 0.01 * max(total_call_premium + total_put_premium, 1.0):
        net_premium_flow = "NEUTRAL"
    elif net_premium > 0:
        net_premium_flow = "NET_BUYER_CALLS"
    else:
        net_premium_flow = "NET_BUYER_PUTS"

    gex_sign = "POSITIVE" if gex_sum >= 0 else "NEGATIVE"

    # ── Direction determination ────────────────────────────────────────────
    bullish_votes = 0
    bearish_votes = 0

    if net_delta > DELTA_PRESSURE_STRONG:
        bullish_votes += 2
    elif net_delta < -DELTA_PRESSURE_STRONG:
        bearish_votes += 2

    if pcvr < PCVR_BULLISH:
        bullish_votes += 2
        notes.append(f"low_pcvr_bullish_{pcvr:.2f}")
    elif pcvr > PCVR_BEARISH:
        bearish_votes += 2
        notes.append(f"high_pcvr_bearish_{pcvr:.2f}")

    if "CALLS" in net_premium_flow:
        bullish_votes += 1
    elif "PUTS" in net_premium_flow:
        bearish_votes += 1

    if gex_sign == "NEGATIVE":
        # Negative GEX → big moves likely, amplify dominant direction
        notes.append("negative_gex_volatile_conditions")
        if bullish_votes > bearish_votes:
            bullish_votes += 1
        elif bearish_votes > bullish_votes:
            bearish_votes += 1

    if bullish_votes > bearish_votes:
        flow_direction = "BULLISH"
        flow_confidence = min(0.95, 0.40 + bullish_votes * 0.12)
    elif bearish_votes > bullish_votes:
        flow_direction = "BEARISH"
        flow_confidence = min(0.95, 0.40 + bearish_votes * 0.12)
    else:
        flow_direction = "NEUTRAL"
        flow_confidence = 0.25

    # ── Vanna exposure alert ───────────────────────────────────────────────
    if vanna_sum > VANNA_THRESHOLD:
        notes.append("high_vanna_exposure_iv_move_amplifier")
        flow_confidence = min(0.95, flow_confidence + 0.08)

    # ── Score boost & aggressive entry ────────────────────────────────────
    # Max +10 pts to oi_volume_confirmation component
    score_boost = 0.0
    aggressive_entry = False

    if flow_confidence >= 0.80:
        score_boost = 10.0
        aggressive_entry = True
        notes.append("aggressive_orderflow_entry_unlocked")
    elif flow_confidence >= 0.65:
        score_boost = 6.0
        notes.append("strong_orderflow_boost")
    elif flow_confidence >= 0.50:
        score_boost = 3.0

    log.info(
        "Order flow analyzed",
        direction=flow_direction,
        confidence=round(flow_confidence, 3),
        pcvr=round(pcvr, 3),
        gex_sign=gex_sign,
        net_delta=round(net_delta, 3),
        boost=score_boost,
        aggressive=aggressive_entry,
    )

    return OrderFlowResult(
        net_delta_pressure=round(net_delta, 4),
        gex_estimate_usd=round(gex_sum, 2),
        gex_sign=gex_sign,
        vanna_exposure_usd=round(vanna_sum, 2),
        put_call_volume_ratio=round(pcvr, 4),
        net_premium_flow=net_premium_flow,
        flow_direction=flow_direction,
        flow_confidence=round(flow_confidence, 4),
        score_boost=score_boost,
        aggressive_entry=aggressive_entry,
        notes=notes,
    )
