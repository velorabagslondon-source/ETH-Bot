"""
app/engine/signal_explainer.py

Signal Explanation Engine.

Converts raw signal data into plain-English explanations covering:
  - Why this trade exists (edge summary)
  - Volatility context
  - Market regime context
  - Risk warning
  - Confidence score narrative
  - Grade justification

Compatible with Python 3.9, no external dependencies beyond stdlib.
"""
from __future__ import annotations

from typing import Optional


def _grade_label(grade: str) -> str:
    labels = {
        "A+": "Highest conviction — all filters passed with strong confluence",
        "A":  "High conviction — multiple confirming signals aligned",
        "B":  "Moderate conviction — edge present but with some uncertainty",
        "C":  "Low conviction — marginal setup, small size recommended",
    }
    return labels.get(grade, "Grade undefined")


def _confidence_narrative(score: float) -> str:
    if score >= 85:
        return "Very high confidence. Model sees exceptional alignment across momentum, volatility structure, and regime."
    if score >= 70:
        return "High confidence. Core signals align well; minor uncertainties remain in macro context."
    if score >= 55:
        return "Moderate confidence. Setup is valid but asymmetric — sizing discipline is important."
    return "Lower confidence. Edge is present but narrow. Treat as exploratory; strict stop adherence required."


def _volatility_explanation(
    vol_regime: Optional[str],
    iv_rv_ratio: Optional[float],
    dvol_rank: Optional[float],
    mark_iv: Optional[float],
) -> str:
    parts = []
    if dvol_rank is not None:
        if dvol_rank >= 80:
            parts.append(f"DVOL rank at {dvol_rank:.0f}% — volatility is historically elevated, options are expensive")
        elif dvol_rank >= 50:
            parts.append(f"DVOL rank at {dvol_rank:.0f}% — moderate volatility environment")
        else:
            parts.append(f"DVOL rank at {dvol_rank:.0f}% — volatility is suppressed, options are relatively cheap")

    if iv_rv_ratio is not None:
        if iv_rv_ratio > 1.3:
            parts.append(f"IV/RV ratio of {iv_rv_ratio:.2f} suggests options are overpriced relative to realised movement")
        elif iv_rv_ratio < 0.8:
            parts.append(f"IV/RV ratio of {iv_rv_ratio:.2f} — implied vol is cheap versus recent realised activity (long vol favoured)")
        else:
            parts.append(f"IV/RV ratio of {iv_rv_ratio:.2f} — implied and realised volatility are roughly in balance")

    if mark_iv is not None:
        parts.append(f"Implied volatility: {mark_iv:.1f}%")

    if vol_regime:
        regime_map = {
            "HIGH_VOL": "Market is in a high-volatility regime — directional options carry elevated premium",
            "LOW_VOL": "Market is in a low-volatility regime — premium is cheap but breakout risk is real",
            "NORMAL": "Volatility is within normal historical range",
            "EXPANDING": "Volatility is expanding — trend-following strategies are favoured",
            "CONTRACTING": "Volatility is contracting — mean-reversion strategies are favoured",
        }
        parts.append(regime_map.get(vol_regime, f"Vol regime: {vol_regime}"))

    return ". ".join(parts) + "." if parts else "Volatility data unavailable."


def _regime_explanation(
    regime: Optional[str],
    bias: Optional[str],
) -> str:
    regime_map = {
        "TRENDING_UP":     "ETH is in an established uptrend — bullish momentum is dominant",
        "TRENDING_DOWN":   "ETH is in an established downtrend — bearish pressure is dominant",
        "RANGING":         "ETH is ranging between defined support and resistance levels",
        "BREAKOUT_UP":     "Price is breaking above a key resistance — momentum is accelerating upward",
        "BREAKOUT_DOWN":   "Price is breaking below a key support — momentum is accelerating downward",
        "CONSOLIDATING":   "Market is consolidating after a recent move — direction is uncertain",
        "HIGH_VOLATILITY": "High-volatility regime active — large moves in either direction are possible",
        "LOW_VOLATILITY":  "Low-volatility compression — potential energy building for a breakout",
        "NEUTRAL":         "No strong directional bias detected — market is balanced",
        "BULLISH":         "Market structure is broadly bullish",
        "BEARISH":         "Market structure is broadly bearish",
    }
    regime_str = regime_map.get(regime or "", f"Regime: {regime}") if regime else "Regime data unavailable"
    bias_map = {
        "BULLISH":  "Signal bias is bullish — long exposure is favoured",
        "BEARISH":  "Signal bias is bearish — short exposure or puts are favoured",
        "NEUTRAL":  "No directional bias — volatility play or market-neutral structure",
    }
    bias_str = bias_map.get(bias or "", "")
    return f"{regime_str}. {bias_str}".strip(". ") + "."


def _risk_warning(
    grade: str,
    stop_loss: float,
    entry_price: float,
    strategy: str,
) -> str:
    if entry_price <= 0:
        return "Risk parameters unavailable. Always use a stop loss."

    risk_pct = abs((entry_price - stop_loss) / entry_price * 100)
    base = f"Stop loss is {risk_pct:.1f}% from entry."

    grade_risk = {
        "A+": "This is a high-grade setup; still never risk more than you can afford to lose.",
        "A":  "Strong setup but crypto markets are inherently volatile — honour your stop.",
        "B":  "Moderate grade — strict stop discipline is essential here.",
        "C":  "Low-grade signal — consider reduced position size.",
    }
    extra = grade_risk.get(grade, "Always manage risk.")

    strategy_note = ""
    if "long_call" in strategy or "long_put" in strategy:
        strategy_note = " Options can expire worthless — maximum loss is the premium paid."
    elif "spread" in strategy:
        strategy_note = " Spread strategies cap both max profit and max loss."
    elif "straddle" in strategy or "strangle" in strategy:
        strategy_note = " Volatility strategies require significant price movement to profit."
    elif "iron_condor" in strategy or "short_strangle" in strategy:
        strategy_note = " Short-volatility strategies carry theoretically unlimited risk if unhedged."

    return f"{base} {extra}{strategy_note}"


def build_explanation(
    *,
    grade: str,
    score: float,
    bias: Optional[str] = None,
    regime: Optional[str] = None,
    vol_regime: Optional[str] = None,
    iv_rv_ratio: Optional[float] = None,
    dvol_rank: Optional[float] = None,
    mark_iv: Optional[float] = None,
    entry_price: float = 0.0,
    stop_loss: float = 0.0,
    strategy: str = "",
    instrument: str = "",
    eth_spot: float = 0.0,
    notes: Optional[list] = None,
) -> dict:
    """
    Build a complete explanation dict for a signal.

    Returns:
        {
            "edge_summary": str,
            "volatility_reason": str,
            "regime_reason": str,
            "risk_warning": str,
            "confidence_narrative": str,
            "grade_label": str,
        }
    """
    # Edge summary — combine bias + regime + score into one sentence
    direction_word = {"BULLISH": "long", "BEARISH": "short", "NEUTRAL": "neutral"}.get(bias or "", "directional")
    spot_str = f" (ETH at ${eth_spot:,.0f})" if eth_spot else ""
    instrument_str = f" on {instrument}" if instrument else ""
    edge_summary = (
        f"A {direction_word} signal{instrument_str}{spot_str} scored {score:.0f}/100. "
        f"{_grade_label(grade)}."
    )
    if notes:
        top_notes = [str(n) for n in notes[:3]]
        edge_summary += " Key signals: " + "; ".join(top_notes) + "."

    return {
        "edge_summary": edge_summary,
        "volatility_reason": _volatility_explanation(vol_regime, iv_rv_ratio, dvol_rank, mark_iv),
        "regime_reason": _regime_explanation(regime, bias),
        "risk_warning": _risk_warning(grade, stop_loss, entry_price, strategy),
        "confidence_narrative": _confidence_narrative(score),
        "grade_label": _grade_label(grade),
    }
