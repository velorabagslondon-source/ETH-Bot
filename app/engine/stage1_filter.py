"""
app/engine/stage1_filter.py

Stage 1: Contract Filter

Applies hard exclusion thresholds to all option contracts.
Any contract failing a filter is excluded from further evaluation.

Filter criteria (all from config.filter):
  - DTE range [min_dte, max_dte]
  - Minimum open interest
  - Minimum 24h volume
  - Max bid-ask spread %
  - Minimum bid value
  - Minimum mark price
  - Moneyness range
  - IV divergence from ATM IV
"""
from __future__ import annotations

from typing import List, Tuple

import numpy as np

from app.config import get_config
from app.deribit.models import MarketSnapshot, OptionSummary
from app.logger import get_stage_logger

log = get_stage_logger(1, "filter")


def _compute_atm_iv(options: List[OptionSummary], spot: float) -> float:
    """Compute approximate ATM IV from nearest-strike options."""
    if not options or spot <= 0:
        return 0.0
    atm_options = sorted(
        [o for o in options if o.mark_iv is not None],
        key=lambda o: abs(o.strike - spot),
    )[:10]
    ivs = [o.mark_iv for o in atm_options if o.mark_iv and o.mark_iv > 0]
    return float(np.mean(ivs)) if ivs else 0.0


def run(snapshot: MarketSnapshot) -> Tuple[List[OptionSummary], List[OptionSummary]]:
    """
    Run Stage 1 filter on all options in the snapshot.

    Returns:
        (passed, rejected) tuple of OptionSummary lists.
        Passed options have passed_filter=True set.
    """
    cfg = get_config().filters
    options = snapshot.options
    spot = snapshot.eth_spot

    log.info("Stage 1: Filtering contracts", total=len(options), spot=spot)

    atm_iv = _compute_atm_iv(options, spot)
    log.debug("ATM IV computed", atm_iv=round(atm_iv, 2))

    passed: List[OptionSummary] = []
    rejected: List[OptionSummary] = []

    for opt in options:
        reject_reason = _check_contract(opt, spot, atm_iv, cfg)
        if reject_reason:
            opt.filter_reject_reason = reject_reason
            opt.passed_filter = False
            rejected.append(opt)
        else:
            opt.passed_filter = True
            passed.append(opt)

    log.info(
        "Stage 1: Filter complete",
        passed=len(passed),
        rejected=len(rejected),
        total=len(options),
    )
    return passed, rejected


def _check_contract(
    opt: OptionSummary,
    spot: float,
    atm_iv: float,
    cfg,
) -> str | None:
    """
    Apply all filter checks to a single option.
    Returns None if passed, or a rejection reason string.
    """
    # DTE range
    if opt.dte_int < cfg.min_dte:
        return f"DTE too low: {opt.dte_int} < {cfg.min_dte}"
    if opt.dte_int > cfg.max_dte:
        return f"DTE too high: {opt.dte_int} > {cfg.max_dte}"

    # Open interest
    if opt.open_interest < cfg.min_open_interest:
        return f"OI too low: {opt.open_interest:.0f} < {cfg.min_open_interest}"

    # Volume
    if opt.volume_24h < cfg.min_volume_24h:
        return f"Volume too low: {opt.volume_24h:.0f} < {cfg.min_volume_24h}"

    # Spread %
    if opt.spread_pct is not None and opt.spread_pct > cfg.max_spread_pct:
        return f"Spread too wide: {opt.spread_pct:.3f} > {cfg.max_spread_pct}"

    # Minimum bid value
    if opt.bid_price is not None and opt.bid_price < cfg.min_bid_value:
        return f"Bid too low: {opt.bid_price:.4f} < {cfg.min_bid_value}"

    # Minimum mark price
    if opt.mark_price < cfg.min_mark_price:
        return f"Mark price too low: {opt.mark_price:.4f} < {cfg.min_mark_price}"

    # Moneyness range
    if opt.moneyness is not None:
        if opt.moneyness < cfg.moneyness_lower:
            return f"Too far OTM (low): {opt.moneyness:.3f} < {cfg.moneyness_lower}"
        if opt.moneyness > cfg.moneyness_upper:
            return f"Too far OTM (high): {opt.moneyness:.3f} > {cfg.moneyness_upper}"

    # IV divergence from ATM IV
    if atm_iv > 0 and opt.mark_iv is not None and opt.mark_iv > 0:
        iv_div = abs(opt.mark_iv - atm_iv)
        if iv_div > cfg.max_iv_divergence_volpts:
            return f"IV divergence: {iv_div:.1f} > {cfg.max_iv_divergence_volpts}"

    return None
