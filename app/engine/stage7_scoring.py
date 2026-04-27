"""
app/engine/stage7_scoring.py

Stage 7: Signal Scoring Engine

Computes the 11-component weighted score for each candidate that passed
all prior stages. Scores are in [0, max_weight] per component and
summed to a total in [0, 100].

Components:
  1.  directional_edge       (18 pts) — Bias strength + multi-TF agreement
  2.  volatility_edge        (16 pts) — IV/RV ratio + vol regime
  3.  skew_dislocation       (10 pts) — Put-call skew vs historical norm
  4.  oi_volume_confirmation (10 pts) — OI and volume vs thresholds
  5.  strike_optimization    ( 9 pts) — Moneyness + EM alignment
  6.  expiry_quality         ( 7 pts) — DTE quality + quarterly premium
  7.  liquidity_quality      ( 9 pts) — Spread % + bid depth
  8.  payoff_asymmetry       ( 8 pts) — Max gain / max loss ratio estimate
  9.  expected_move_alignment( 7 pts) — Strike within expected move range
  10. regime_fit             ( 4 pts) — Strategy vs regime compatibility
  11. portfolio_clearance    ( 2 pts) — Portfolio-level context bonus
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from app.config import get_config
from app.deribit.models import OptionSummary
from app.engine.stage2_volatility import VolatilityContext
from app.engine.stage3_eth_context import ETHContext
from app.engine.stage4_regime import RegimeResult
from app.engine.stage5_expected_move import CandidateMoveContext
from app.engine.stage6_strategy import StrategyRecommendation
from app.engine.stage6b_entry_timing import EntryTimingResult
from app.logger import get_stage_logger
from app.utils.math_utils import clip_score, normalize_to_range, safe_divide

log = get_stage_logger(7, "scoring")


@dataclass
class ComponentScores:
    """Individual component scores before weighting."""
    directional_edge: float = 0.0
    volatility_edge: float = 0.0
    skew_dislocation: float = 0.0
    oi_volume_confirmation: float = 0.0
    strike_optimization: float = 0.0
    expiry_quality: float = 0.0
    liquidity_quality: float = 0.0
    payoff_asymmetry: float = 0.0
    expected_move_alignment: float = 0.0
    regime_fit: float = 0.0
    portfolio_clearance: float = 0.0

    def to_dict(self) -> dict:
        return {
            "directional_edge": self.directional_edge,
            "volatility_edge": self.volatility_edge,
            "skew_dislocation": self.skew_dislocation,
            "oi_volume_confirmation": self.oi_volume_confirmation,
            "strike_optimization": self.strike_optimization,
            "expiry_quality": self.expiry_quality,
            "liquidity_quality": self.liquidity_quality,
            "payoff_asymmetry": self.payoff_asymmetry,
            "expected_move_alignment": self.expected_move_alignment,
            "regime_fit": self.regime_fit,
            "portfolio_clearance": self.portfolio_clearance,
        }


@dataclass
class ScoringResult:
    """Full scoring result for one candidate."""
    instrument_name: str
    total_score: float
    grade: str  # A+ / A / B / FAIL
    components: ComponentScores
    is_signal: bool
    notes: List[str] = field(default_factory=list)


def run(
    candidates: List[OptionSummary],
    strategies: Dict[str, StrategyRecommendation],
    timing_results: Dict[str, EntryTimingResult],
    vol_contexts: Dict[str, VolatilityContext],
    em_contexts: Dict[str, CandidateMoveContext],
    eth_ctx: ETHContext,
    regime: RegimeResult,
    portfolio_clearance_bonus: float = 0.0,
) -> Dict[str, ScoringResult]:
    """
    Run Stage 7 scoring on all candidates that have ENTER timing.

    Returns:
        Dict mapping instrument_name → ScoringResult.
    """
    cfg = get_config()
    weights = cfg.scoring
    gate = cfg.gate
    log.info("Stage 7: Running signal scoring")

    results: Dict[str, ScoringResult] = {}

    for opt in candidates:
        strat = strategies.get(opt.instrument_name)
        timing = timing_results.get(opt.instrument_name)
        vc = vol_contexts.get(opt.instrument_name)
        em = em_contexts.get(opt.instrument_name)

        # Only score candidates with ENTER timing and non-skip strategy
        if not strat or strat.skippable:
            continue
        if not timing or timing.decision != "ENTER":
            continue

        components = _score_all_components(
            opt=opt,
            strat=strat,
            vc=vc,
            em=em,
            eth_ctx=eth_ctx,
            regime=regime,
            weights=weights,
            portfolio_clearance_bonus=portfolio_clearance_bonus,
        )

        total = sum(components.to_dict().values())
        total = min(100.0, max(0.0, total))

        grade = _assign_grade(total, gate)
        is_signal = grade in ["A+", "A"] or (grade == "B" and gate.send_b_grade)

        notes: List[str] = []
        if strat.notes:
            notes.extend(strat.notes)
        if em and em.is_inside_em:
            notes.append("inside_expected_move")

        result = ScoringResult(
            instrument_name=opt.instrument_name,
            total_score=round(total, 2),
            grade=grade,
            components=components,
            is_signal=is_signal,
            notes=notes,
        )
        results[opt.instrument_name] = result

        log.debug(
            "Candidate scored",
            instrument=opt.instrument_name,
            score=round(total, 2),
            grade=grade,
            is_signal=is_signal,
        )

    signals = sum(1 for r in results.values() if r.is_signal)
    log.info("Stage 7: Scoring complete", scored=len(results), signals=signals)
    return results


def _score_all_components(
    opt: OptionSummary,
    strat: StrategyRecommendation,
    vc: Optional[VolatilityContext],
    em: Optional[CandidateMoveContext],
    eth_ctx: ETHContext,
    regime: RegimeResult,
    weights,
    portfolio_clearance_bonus: float,
) -> ComponentScores:
    """Score all 11 components for one candidate."""
    w = weights

    # 1. Directional edge
    de = _score_directional_edge(eth_ctx, strat, w.directional_edge)

    # 2. Volatility edge
    ve = _score_volatility_edge(vc, w.volatility_edge) if vc else 0.0

    # 3. Skew dislocation
    sd = _score_skew_dislocation(vc, strat, w.skew_dislocation) if vc else 0.0

    # 4. OI / Volume confirmation
    ov = _score_oi_volume(opt, w.oi_volume_confirmation)

    # 5. Strike optimization
    so = _score_strike_optimization(opt, em, w.strike_optimization)

    # 6. Expiry quality
    eq = _score_expiry_quality(strat, w.expiry_quality)

    # 7. Liquidity quality
    lq = _score_liquidity(opt, w.liquidity_quality)

    # 8. Payoff asymmetry
    pa = _score_payoff_asymmetry(opt, strat, w.payoff_asymmetry)

    # 9. Expected move alignment
    ema_score = _score_em_alignment(em, w.expected_move_alignment)

    # 10. Regime fit
    rf = _score_regime_fit(regime, strat, w.regime_fit)

    # 11. Portfolio clearance
    pc = clip_score(portfolio_clearance_bonus, w.portfolio_clearance)

    return ComponentScores(
        directional_edge=de,
        volatility_edge=ve,
        skew_dislocation=sd,
        oi_volume_confirmation=ov,
        strike_optimization=so,
        expiry_quality=eq,
        liquidity_quality=lq,
        payoff_asymmetry=pa,
        expected_move_alignment=ema_score,
        regime_fit=rf,
        portfolio_clearance=pc,
    )


def _score_directional_edge(eth_ctx: ETHContext, strat: StrategyRecommendation, max_pts: float) -> float:
    if not strat.directional_alignment:
        return 0.0
    score = eth_ctx.bias_strength * max_pts
    if eth_ctx.multi_tf_agreement:
        score *= 1.15
    return clip_score(score, max_pts)


def _score_volatility_edge(vc: VolatilityContext, max_pts: float) -> float:
    ratio = vc.iv_rv_ratio
    if ratio < 0.80:        # Very cheap
        norm = 1.0
    elif ratio < 1.0:       # Cheap
        norm = normalize_to_range(ratio, 0.80, 1.0, clamp=True)
        norm = 1.0 - norm * 0.3  # Still good
    elif ratio < 1.30:      # Fair
        norm = 0.60
    elif ratio < 1.50:      # Expensive
        norm = 0.30
    else:                    # Very expensive
        norm = 0.10
    return clip_score(norm * max_pts, max_pts)


def _score_skew_dislocation(vc: VolatilityContext, strat: StrategyRecommendation, max_pts: float) -> float:
    skew = vc.put_call_skew
    z = vc.skew_z_score
    is_put = strat.option_type == "put"
    # High put skew benefits put buyers, penalizes call buyers
    if is_put and skew > 2.0:
        norm = normalize_to_range(abs(z), 0.5, 3.0)
        return clip_score(norm * max_pts, max_pts)
    elif not is_put and skew < 0:
        norm = normalize_to_range(abs(z), 0.5, 3.0)
        return clip_score(norm * max_pts, max_pts)
    elif abs(z) < 0.5:
        return clip_score(0.5 * max_pts, max_pts)  # Neutral skew = partial score
    return clip_score(0.2 * max_pts, max_pts)


def _score_oi_volume(opt: OptionSummary, max_pts: float) -> float:
    cfg_filter = get_config().filters
    oi_norm = normalize_to_range(opt.open_interest, cfg_filter.min_open_interest, cfg_filter.min_open_interest * 20)
    vol_norm = normalize_to_range(opt.volume_24h, cfg_filter.min_volume_24h, cfg_filter.min_volume_24h * 50)
    combined = (oi_norm * 0.6 + vol_norm * 0.4)
    return clip_score(combined * max_pts, max_pts)


def _score_strike_optimization(opt: OptionSummary, em: Optional[CandidateMoveContext], max_pts: float) -> float:
    if opt.moneyness is None:
        return clip_score(0.3 * max_pts, max_pts)
    # Ideal moneyness: slightly OTM (0.92-0.98 for puts, 1.02-1.08 for calls)
    is_call = opt.option_type == "call"
    m = opt.moneyness
    if is_call:
        ideal_low, ideal_high = 1.02, 1.08
    else:
        ideal_low, ideal_high = 0.92, 0.98
    if ideal_low <= m <= ideal_high:
        moneyness_score = 1.0
    elif (is_call and 1.0 < m < 1.02) or (not is_call and 0.98 < m < 1.0):
        moneyness_score = 0.7  # ATM or barely OTM
    elif (is_call and 1.08 < m < 1.15) or (not is_call and 0.85 < m < 0.92):
        moneyness_score = 0.6  # Further OTM still ok
    else:
        moneyness_score = 0.3
    return clip_score(moneyness_score * max_pts, max_pts)


def _score_expiry_quality(strat: StrategyRecommendation, max_pts: float) -> float:
    quality_map = {"EXCELLENT": 1.0, "GOOD": 0.80, "OK": 0.55, "POOR": 0.20}
    norm = quality_map.get(strat.expiry_quality, 0.5)
    bonus = 0.10 if strat.is_quarterly else 0.0
    return clip_score((norm + bonus) * max_pts, max_pts)


def _score_liquidity(opt: OptionSummary, max_pts: float) -> float:
    cfg = get_config().filters
    spread_pct = opt.spread_pct or 0.10
    spread_score = normalize_to_range(spread_pct, cfg.max_spread_pct, 0.01)
    bid_score = normalize_to_range(opt.bid_price or 0.0, cfg.min_bid_value, cfg.min_bid_value * 10)
    combined = spread_score * 0.6 + bid_score * 0.4
    return clip_score(combined * max_pts, max_pts)


def _score_payoff_asymmetry(opt: OptionSummary, strat: StrategyRecommendation, max_pts: float) -> float:
    cost = opt.mid_price or opt.mark_price
    if not cost or cost <= 0:
        return 0.0
    # For long options: max gain is theoretically large vs cost paid
    # Use underlying price as proxy for max move potential
    underlying = opt.underlying_price or 3000.0
    max_gain_estimate = underlying * 0.10  # 10% move at minimum
    ratio = max_gain_estimate / cost
    norm = normalize_to_range(ratio, 1.0, 30.0)
    return clip_score(norm * max_pts, max_pts)


def _score_em_alignment(em: Optional[CandidateMoveContext], max_pts: float) -> float:
    if not em:
        return clip_score(0.4 * max_pts, max_pts)
    return clip_score(em.alignment_score * max_pts, max_pts)


def _score_regime_fit(regime: RegimeResult, strat: StrategyRecommendation, max_pts: float) -> float:
    if strat.strategy in regime.preferred_strategies:
        fit = 1.0
    elif regime.regime != "UNCERTAIN" and strat.directional_alignment:
        fit = 0.6
    else:
        fit = 0.2
    conf_bonus = regime.confidence * 0.2
    return clip_score((fit + conf_bonus) * max_pts, max_pts)


def _assign_grade(score: float, gate) -> str:
    if score >= gate.score_threshold_a_plus:
        return "A+"
    elif score >= gate.score_threshold_a:
        return "A"
    elif score >= gate.score_threshold_b:
        return "B"
    else:
        return "FAIL"
