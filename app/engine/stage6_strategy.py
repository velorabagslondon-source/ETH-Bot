"""
app/engine/stage6_strategy.py

Stage 6: Strategy Selection Engine

For each viable candidate, determines the best strategy type, optimal
strike, and expiry recommendation based on:
  - Regime (Stage 4)
  - ETH directional bias (Stage 3)
  - Volatility regime (Stage 2)
  - Expected move alignment (Stage 5)
  - Option characteristics (DTE, moneyness, liquidity)

Outputs a StrategyRecommendation per candidate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from app.config import get_config
from app.deribit.models import OptionSummary
from app.engine.stage2_volatility import VolatilityContext
from app.engine.stage3_eth_context import ETHContext
from app.engine.stage4_regime import RegimeResult
from app.engine.stage5_expected_move import CandidateMoveContext
from app.logger import get_stage_logger
from app.utils.time_utils import is_quarterly_expiry

log = get_stage_logger(6, "strategy")

# Strategy type constants
LONG_CALL = "long_call"
LONG_PUT = "long_put"
BULL_CALL_SPREAD = "bull_call_spread"
BEAR_PUT_SPREAD = "bear_put_spread"
LONG_STRADDLE = "long_straddle"
LONG_STRANGLE = "long_strangle"
IRON_CONDOR = "iron_condor"
SHORT_STRANGLE = "short_strangle"
SKIP = "skip"


@dataclass
class StrategyRecommendation:
    """Strategy recommendation for a single candidate option."""
    instrument_name: str
    strategy: str
    rationale: str
    directional_alignment: bool
    vol_alignment: bool
    expiry_quality: str  # EXCELLENT / GOOD / OK / POOR
    dte: float
    is_quarterly: bool
    moneyness: Optional[float]
    strike: float
    option_type: str
    skippable: bool = False
    notes: List[str] = field(default_factory=list)


def run(
    candidates: List[OptionSummary],
    regime: RegimeResult,
    eth_ctx: ETHContext,
    vol_contexts: Dict[str, VolatilityContext],
    em_contexts: Dict[str, CandidateMoveContext],
) -> Dict[str, StrategyRecommendation]:
    """
    Run Stage 6 strategy selection.

    Returns:
        Dict mapping instrument_name → StrategyRecommendation.
    """
    log.info(
        "Stage 6: Running strategy selection",
        candidates=len(candidates),
        regime=regime.regime,
        bias=regime.bias,
    )

    results: Dict[str, StrategyRecommendation] = {}
    cfg = get_config()

    for opt in candidates:
        vc = vol_contexts.get(opt.instrument_name)
        em = em_contexts.get(opt.instrument_name)
        if not vc:
            continue

        rec = _select_strategy(opt, regime, eth_ctx, vc, em, cfg)
        if rec:
            results[opt.instrument_name] = rec

    skippable = sum(1 for r in results.values() if r.skippable)
    log.info(
        "Stage 6: Strategy selection complete",
        total=len(results),
        skippable=skippable,
    )
    return results


def _select_strategy(
    opt: OptionSummary,
    regime: RegimeResult,
    eth_ctx: ETHContext,
    vc: VolatilityContext,
    em: Optional[CandidateMoveContext],
    cfg,
) -> Optional[StrategyRecommendation]:
    """Determine strategy for a single candidate."""
    notes: List[str] = []
    is_call = opt.option_type == "call"
    is_put = opt.option_type == "put"
    bias = regime.bias

    # Directional alignment check
    directional_align = (
        (bias == "BULLISH" and is_call) or
        (bias == "BEARISH" and is_put) or
        bias == "NEUTRAL"
    )

    # Vol alignment: cheap IV favors buying, expensive favors selling
    vol_align = vc.vol_regime in ["CHEAP", "FAIR"]

    # Determine strategy
    if regime.regime in ["TRENDING_LOW_VOL", "TRENDING_HIGH_VOL"]:
        if not directional_align:
            return StrategyRecommendation(
                instrument_name=opt.instrument_name,
                strategy=SKIP,
                rationale=f"Direction mismatch: {bias} bias, {'call' if is_call else 'put'} not aligned",
                directional_alignment=False,
                vol_alignment=vol_align,
                expiry_quality=_rate_expiry(opt),
                dte=opt.dte,
                is_quarterly=opt.is_quarterly,
                moneyness=opt.moneyness,
                strike=opt.strike,
                option_type=opt.option_type,
                skippable=True,
                notes=notes,
            )

        if regime.regime == "TRENDING_LOW_VOL" and vol_align:
            strategy = LONG_CALL if is_call else LONG_PUT
            rationale = f"Trending {bias.lower()} + cheap IV: direct debit play"
        else:
            strategy = BULL_CALL_SPREAD if is_call else BEAR_PUT_SPREAD
            rationale = f"Trending {bias.lower()} + elevated IV: use spread to reduce premium cost"
            notes.append("spread_preferred_elevated_iv")

    elif regime.regime in ["VOL_EXPANSION"]:
        strategy = LONG_CALL if is_call else LONG_PUT
        rationale = "Vol expansion regime: long options benefit from IV increase"
        notes.append("vol_expansion_play")

    elif regime.regime in ["RANGING_LOW_VOL", "VOL_COMPRESSION"]:
        # Premium selling preferred — mark these as skippable for debit buyers
        strategy = SKIP
        rationale = f"Regime {regime.regime} favors premium selling, not debit plays"
        return StrategyRecommendation(
            instrument_name=opt.instrument_name,
            strategy=strategy,
            rationale=rationale,
            directional_alignment=directional_align,
            vol_alignment=False,
            expiry_quality=_rate_expiry(opt),
            dte=opt.dte,
            is_quarterly=opt.is_quarterly,
            moneyness=opt.moneyness,
            strike=opt.strike,
            option_type=opt.option_type,
            skippable=True,
            notes=notes,
        )

    elif regime.regime == "RANGING_HIGH_VOL":
        strategy = SKIP
        rationale = "Ranging high-vol: no clean directional setup"
        return StrategyRecommendation(
            instrument_name=opt.instrument_name,
            strategy=strategy,
            rationale=rationale,
            directional_alignment=directional_align,
            vol_alignment=False,
            expiry_quality=_rate_expiry(opt),
            dte=opt.dte,
            is_quarterly=opt.is_quarterly,
            moneyness=opt.moneyness,
            strike=opt.strike,
            option_type=opt.option_type,
            skippable=True,
            notes=notes,
        )

    else:
        # UNCERTAIN
        strategy = SKIP
        rationale = "UNCERTAIN regime: no strategy selected"
        return StrategyRecommendation(
            instrument_name=opt.instrument_name,
            strategy=strategy,
            rationale=rationale,
            directional_alignment=directional_align,
            vol_alignment=vol_align,
            expiry_quality=_rate_expiry(opt),
            dte=opt.dte,
            is_quarterly=opt.is_quarterly,
            moneyness=opt.moneyness,
            strike=opt.strike,
            option_type=opt.option_type,
            skippable=True,
            notes=notes,
        )

    # Add expected move notes
    if em:
        if em.is_inside_em:
            notes.append("strike_inside_expected_move")
        else:
            notes.append("strike_outside_expected_move")

    expiry_quality = _rate_expiry(opt)
    if expiry_quality == "POOR":
        notes.append("poor_expiry_quality")

    return StrategyRecommendation(
        instrument_name=opt.instrument_name,
        strategy=strategy,
        rationale=rationale,
        directional_alignment=directional_align,
        vol_alignment=vol_align,
        expiry_quality=expiry_quality,
        dte=opt.dte,
        is_quarterly=opt.is_quarterly,
        moneyness=opt.moneyness,
        strike=opt.strike,
        option_type=opt.option_type,
        skippable=(strategy == SKIP),
        notes=notes,
    )


def _rate_expiry(opt: OptionSummary) -> str:
    """Rate expiry quality based on DTE and quarterly status."""
    dte = opt.dte_int
    if opt.is_quarterly and 14 <= dte <= 35:
        return "EXCELLENT"
    elif 7 <= dte <= 21:
        return "EXCELLENT"
    elif 21 < dte <= 35:
        return "GOOD"
    elif 4 <= dte < 7 or 35 < dte <= 45:
        return "OK"
    else:
        return "POOR"
