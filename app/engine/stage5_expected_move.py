"""
app/engine/stage5_expected_move.py

Stage 5: Expected Move Engine

Computes the implied 1-standard-deviation expected move for each expiry
in the candidate pool. Used to assess whether a candidate strike sits
within or outside the market's implied price range.

Outputs per expiry:
  - Expected move ± (in USD)
  - Expected move % (relative to spot)
  - Lower and upper price range bounds
  - Whether candidate strike is inside or outside expected move
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from app.config import get_config
from app.deribit.models import MarketSnapshot, OptionSummary
from app.engine.stage2_volatility import VolatilityContext
from app.logger import get_stage_logger
from app.utils.math_utils import expected_move_1sd, expected_move_range
from app.utils.time_utils import expiry_date_str

log = get_stage_logger(5, "expected_move")


@dataclass
class ExpectedMoveResult:
    """Expected move data for a single expiry."""
    expiry_str: str
    dte: float
    atm_iv: float
    spot: float
    move_usd: float
    move_pct: float
    lower_bound: float
    upper_bound: float
    # Options inside/outside the expected move range
    strikes_inside: List[float] = field(default_factory=list)
    strikes_outside: List[float] = field(default_factory=list)


@dataclass
class CandidateMoveContext:
    """Expected move context for a single candidate option."""
    instrument_name: str
    expiry_str: str
    move_usd: float
    move_pct: float
    lower_bound: float
    upper_bound: float
    is_inside_em: bool
    distance_to_bound_usd: float
    distance_to_bound_pct: float
    alignment_score: float  # 0=far outside, 1=right at boundary, bonus for inside


def run(
    snapshot: MarketSnapshot,
    candidates: List[OptionSummary],
    vol_contexts: Dict[str, VolatilityContext],
) -> Dict[str, CandidateMoveContext]:
    """
    Run Stage 5 expected move analysis.

    Args:
        snapshot:      Market snapshot with spot price.
        candidates:    Filtered option candidates.
        vol_contexts:  Stage 2 volatility context per instrument.

    Returns:
        Dict mapping instrument_name → CandidateMoveContext.
    """
    spot = snapshot.eth_spot
    log.info("Stage 5: Computing expected moves", spot=spot, candidates=len(candidates))

    # Group candidates by expiry
    expiry_groups: Dict[str, List[OptionSummary]] = {}
    for opt in candidates:
        key = expiry_date_str(opt.expiry_dt)
        expiry_groups.setdefault(key, []).append(opt)

    # Compute expected move per expiry
    expiry_em: Dict[str, ExpectedMoveResult] = {}
    for expiry_str, group in expiry_groups.items():
        em = _compute_expiry_expected_move(expiry_str, group, spot, vol_contexts)
        if em:
            expiry_em[expiry_str] = em
            log.debug(
                "Expected move computed",
                expiry=expiry_str,
                move_pct=round(em.move_pct * 100, 2),
                lower=round(em.lower_bound, 0),
                upper=round(em.upper_bound, 0),
            )

    # Build per-candidate context
    results: Dict[str, CandidateMoveContext] = {}
    for opt in candidates:
        key = expiry_date_str(opt.expiry_dt)
        em = expiry_em.get(key)
        if not em:
            continue
        ctx = _build_candidate_context(opt, em, spot)
        results[opt.instrument_name] = ctx

    log.info("Stage 5: Expected move analysis complete", analyzed=len(results))
    return results


def _compute_expiry_expected_move(
    expiry_str: str,
    group: List[OptionSummary],
    spot: float,
    vol_contexts: Dict[str, VolatilityContext],
) -> Optional[ExpectedMoveResult]:
    """Compute expected move for a group of options sharing the same expiry."""
    # Get representative DTE and IV from the group
    dte_values = [opt.dte for opt in group if opt.dte > 0]
    if not dte_values:
        return None
    dte = float(np.mean(dte_values))

    # Get ATM IV: prefer from vol context, fallback to mark_iv from near-ATM options
    atm_ivs = []
    for opt in group:
        vc = vol_contexts.get(opt.instrument_name)
        if vc and vc.atm_iv > 0:
            atm_ivs.append(vc.atm_iv)
        elif opt.mark_iv and opt.mark_iv > 0:
            near_atm = abs(opt.strike - spot) / spot < 0.03
            if near_atm:
                atm_ivs.append(opt.mark_iv / 100.0)  # convert to decimal if in vol pts

    if not atm_ivs:
        return None

    atm_iv = float(np.median(atm_ivs))
    # Normalize: if IV looks like vol pts (e.g. 65.0 not 0.65), convert
    if atm_iv > 5.0:
        atm_iv = atm_iv / 100.0

    move_usd = expected_move_1sd(spot, atm_iv, dte)
    lower, upper = expected_move_range(spot, atm_iv, dte)
    move_pct = move_usd / spot if spot > 0 else 0.0

    strikes_inside = [opt.strike for opt in group if lower <= opt.strike <= upper]
    strikes_outside = [opt.strike for opt in group if opt.strike < lower or opt.strike > upper]

    return ExpectedMoveResult(
        expiry_str=expiry_str,
        dte=dte,
        atm_iv=atm_iv,
        spot=spot,
        move_usd=move_usd,
        move_pct=move_pct,
        lower_bound=lower,
        upper_bound=upper,
        strikes_inside=strikes_inside,
        strikes_outside=strikes_outside,
    )


def _build_candidate_context(
    opt: OptionSummary,
    em: ExpectedMoveResult,
    spot: float,
) -> CandidateMoveContext:
    """Build expected move context for a single candidate."""
    is_call = opt.option_type == "call"
    is_inside = em.lower_bound <= opt.strike <= em.upper_bound

    # Distance to nearest expected move boundary
    if is_call:
        dist_usd = opt.strike - em.upper_bound
    else:
        dist_usd = em.lower_bound - opt.strike

    dist_pct = dist_usd / spot if spot > 0 else 0.0

    # Alignment score:
    # - Options at EM boundary score highest (sweet spot for debit strategies)
    # - Deep inside EM = good for spread selling, ok for directional
    # - Far outside EM = low probability, scores low
    if is_inside:
        # Score based on how close to boundary (boundary = 0.8, deep inside = 0.5)
        boundary_dist = abs(dist_usd)
        if boundary_dist < em.move_usd * 0.2:
            alignment_score = 0.85  # Near boundary inside
        elif boundary_dist < em.move_usd * 0.5:
            alignment_score = 0.70
        else:
            alignment_score = 0.55
    else:
        # Outside EM: score decreases with distance
        overshoot = abs(dist_usd) / em.move_usd
        alignment_score = max(0.0, 0.40 - overshoot * 0.20)

    return CandidateMoveContext(
        instrument_name=opt.instrument_name,
        expiry_str=em.expiry_str,
        move_usd=em.move_usd,
        move_pct=em.move_pct,
        lower_bound=em.lower_bound,
        upper_bound=em.upper_bound,
        is_inside_em=is_inside,
        distance_to_bound_usd=dist_usd,
        distance_to_bound_pct=dist_pct,
        alignment_score=alignment_score,
    )
