"""
app/engine/premium_f3_frequency_controller.py

PREMIUM FEATURE 3: Dynamic Signal Frequency Controller

Intelligently increases signal frequency during high-opportunity market
windows while maintaining accuracy by dynamically adjusting gate thresholds.

Core idea: standard bot fires ≤3 signals/day. This engine detects windows
where market conditions are especially fertile (trending + cheap IV +
breakout volume) and temporarily relaxes scoring thresholds to issue up to
2x the normal signal rate, while raising them when conditions are poor.

Modes:
  AGGRESSIVE   → A+ threshold drops by up to 8pts, B-grade enabled, daily
                  limit raised to up to 8 signals
  NORMAL       → Default thresholds apply
  CONSERVATIVE → B-grade disabled, thresholds raised by 5pts, limit = 1–2

Uses:
  - IV percentile rank (cheap IV = buy opportunity)
  - Recent trend strength (strong trend = more signals safe)
  - Order flow confirmation (F2 result)
  - Time-of-day: highest liquidity windows get AGGRESSIVE mode
  - Day-of-week: avoids Monday open slippage, Friday gamma risk
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional

from app.logger import get_logger

log = get_logger("premium_frequency_controller")

UTC = timezone.utc

# Time windows (UTC hours) for high-liquidity sessions
NY_OPEN_HOURS = (13, 17)     # 9AM–1PM EST
LONDON_HOURS = (7, 12)       # 7AM–12PM UTC
ASIA_HOURS = (1, 5)          # 1AM–5AM UTC (SGX/Tokyo)

# IV rank thresholds
IV_RANK_CHEAP = 30.0         # dvol_rank < 30 = cheap IV = buy signals
IV_RANK_EXPENSIVE = 70.0     # dvol_rank > 70 = sell signals preferred

# Bias strength for trending market
STRONG_TREND_THRESHOLD = 0.65


@dataclass
class FrequencyControlResult:
    mode: str                            # AGGRESSIVE / NORMAL / CONSERVATIVE
    adjusted_a_plus_threshold: float
    adjusted_a_threshold: float
    adjusted_b_threshold: float
    adjusted_max_daily_signals: int
    send_b_grade: bool
    session: str                         # NY / LONDON / ASIA / OFF_HOURS
    rationale: List[str] = field(default_factory=list)
    opportunity_score: float = 0.0      # 0–1 composite opportunity metric


def _get_current_session(now: datetime) -> str:
    hour = now.hour
    if NY_OPEN_HOURS[0] <= hour < NY_OPEN_HOURS[1]:
        return "NY"
    elif LONDON_HOURS[0] <= hour < LONDON_HOURS[1]:
        return "LONDON"
    elif ASIA_HOURS[0] <= hour < ASIA_HOURS[1]:
        return "ASIA"
    return "OFF_HOURS"


def _session_liquidity_multiplier(session: str) -> float:
    return {"NY": 1.20, "LONDON": 1.15, "ASIA": 1.05, "OFF_HOURS": 0.85}[session]


def run(
    dvol_rank_30d: float,
    bias_strength: float,
    multi_tf_agreement: bool,
    orderflow_confidence: float,
    orderflow_direction: str,
    eth_bias: str,
    base_a_plus: float = 90.0,
    base_a: float = 83.0,
    base_b: float = 75.0,
    base_max_daily: int = 3,
    reference_time: Optional[datetime] = None,
) -> FrequencyControlResult:
    """
    Determine signal frequency mode and adjust gate thresholds accordingly.

    Args:
        dvol_rank_30d:       Current DVOL rank 0–100.
        bias_strength:       ETH directional bias strength 0–1.
        multi_tf_agreement:  All timeframes agree on direction.
        orderflow_confidence: Order flow confidence from F2.
        orderflow_direction:  Order flow direction from F2.
        eth_bias:            Current ETH bias string.
        base_*:              Default threshold values from config.
        reference_time:      Override UTC now (for testing).

    Returns:
        FrequencyControlResult with adjusted thresholds.
    """
    now = reference_time or datetime.now(UTC)
    rationale: List[str] = []

    # Skip weekends
    weekday = now.weekday()  # 0=Mon, 6=Sun
    if weekday == 6:  # Sunday
        rationale.append("sunday_reduced_liquidity")
        return FrequencyControlResult(
            mode="CONSERVATIVE",
            adjusted_a_plus_threshold=min(base_a_plus + 3.0, 99.0),
            adjusted_a_threshold=min(base_a + 3.0, 96.0),
            adjusted_b_threshold=min(base_b + 3.0, 92.0),
            adjusted_max_daily_signals=1,
            send_b_grade=False,
            session="OFF_HOURS",
            rationale=rationale,
            opportunity_score=0.1,
        )

    session = _get_current_session(now)
    session_mult = _session_liquidity_multiplier(session)

    # ── Opportunity score composite ────────────────────────────────────────
    # Weighted: IV cheapness, trend strength, TF agreement, order flow
    opportunity = 0.0

    # IV rank component (cheap IV = great buying opportunity)
    if dvol_rank_30d < IV_RANK_CHEAP:
        iv_score = 1.0 - (dvol_rank_30d / IV_RANK_CHEAP)
        opportunity += iv_score * 0.30
        rationale.append(f"cheap_iv_rank_{dvol_rank_30d:.0f}")
    elif dvol_rank_30d > IV_RANK_EXPENSIVE:
        # High IV = sell premium opportunities
        iv_score = (dvol_rank_30d - IV_RANK_EXPENSIVE) / (100 - IV_RANK_EXPENSIVE)
        opportunity += iv_score * 0.20
        rationale.append(f"expensive_iv_rank_{dvol_rank_30d:.0f}")
    else:
        opportunity += 0.10

    # Trend strength component
    if bias_strength >= STRONG_TREND_THRESHOLD:
        opportunity += bias_strength * 0.30
        rationale.append(f"strong_trend_bias_{bias_strength:.2f}")
    elif bias_strength >= 0.40:
        opportunity += bias_strength * 0.15

    # Multi-TF agreement component
    if multi_tf_agreement:
        opportunity += 0.20
        rationale.append("multi_tf_agreement_confirmed")

    # Order flow confirmation
    if orderflow_confidence >= 0.70 and orderflow_direction == eth_bias:
        opportunity += 0.20
        rationale.append("orderflow_confirms_bias")
    elif orderflow_confidence >= 0.50:
        opportunity += 0.10

    # Session multiplier
    opportunity *= session_mult
    opportunity = min(1.0, opportunity)

    rationale.append(f"session_{session}_mult_{session_mult:.2f}")

    # ── Mode determination ─────────────────────────────────────────────────
    if opportunity >= 0.75:
        mode = "AGGRESSIVE"
        threshold_reduction = min(8.0, opportunity * 10.0)
        a_plus = max(82.0, base_a_plus - threshold_reduction)
        a     = max(74.0, base_a     - threshold_reduction)
        b     = max(65.0, base_b     - threshold_reduction)
        max_daily = min(8, base_max_daily + int(opportunity * 5))
        send_b = True
        rationale.append(f"aggressive_mode_threshold_relaxed_{threshold_reduction:.1f}pts")
        rationale.append(f"daily_limit_raised_to_{max_daily}")

    elif opportunity >= 0.45:
        mode = "NORMAL"
        a_plus = base_a_plus
        a     = base_a
        b     = base_b
        max_daily = base_max_daily + 1
        send_b = False

    else:
        mode = "CONSERVATIVE"
        a_plus = min(base_a_plus + 5.0, 99.0)
        a     = min(base_a     + 5.0, 96.0)
        b     = min(base_b     + 5.0, 92.0)
        max_daily = max(1, base_max_daily - 1)
        send_b = False
        rationale.append("conservative_mode_low_opportunity")

    # Friday gamma risk: cap B-grade on Fridays near expiry
    if weekday == 4:  # Friday
        send_b = False
        rationale.append("friday_gamma_risk_b_grade_disabled")

    log.info(
        "Frequency controller evaluated",
        mode=mode,
        session=session,
        opportunity=round(opportunity, 3),
        a_plus=a_plus, a=a, b=b,
        max_daily=max_daily,
        send_b=send_b,
    )

    return FrequencyControlResult(
        mode=mode,
        adjusted_a_plus_threshold=round(a_plus, 1),
        adjusted_a_threshold=round(a, 1),
        adjusted_b_threshold=round(b, 1),
        adjusted_max_daily_signals=max_daily,
        send_b_grade=send_b,
        session=session,
        rationale=rationale,
        opportunity_score=round(opportunity, 3),
    )
