"""
app/ai/ai_briefing.py

AI Daily Market Briefing Generator.

Generates a comprehensive morning briefing sent to Telegram and shown
in the dashboard. Covers:

  1. ETH price action and key levels
  2. Volatility environment (DVOL rank, IV/RV)
  3. Market regime and bias assessment
  4. Sentiment synthesis (Fear & Greed + news)
  5. Options market opportunities today
  6. Signals from yesterday — recap + outcomes
  7. Risk warnings and events to watch
  8. AI confidence in today's signals

Generated once per day at bot startup or on /aibrief command.
Stored in AI memory for retrieval.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.logger import get_logger

log = get_logger("ai.briefing")


async def generate_daily_briefing(
    eth_spot: float = 0,
    dvol_rank: float = 0,
    bias: str = "UNKNOWN",
    regime: str = "UNKNOWN",
    vol_regime: str = "UNKNOWN",
    iv_rv_ratio: float = 0,
) -> Optional[str]:
    """
    Generate a comprehensive AI daily market briefing.

    Returns formatted text for Telegram + dashboard, or None if no AI available.
    """
    from app.ai import get_ai_manager
    from app.ai.ai_memory import get_memory
    from app.ai.ai_sentiment import get_sentiment_engine

    ai  = get_ai_manager()
    mem = get_memory()

    if not ai.any_authenticated:
        return None

    # Check if we already generated a briefing today
    existing = mem.today_briefing()
    if existing:
        log.info("Using cached daily briefing")
        return existing["text"]

    log.info("Generating daily AI briefing")

    # Gather context
    sentiment    = await get_sentiment_engine().get_sentiment()
    recent_sigs  = mem.get_recent_signals(10)
    regime_hist  = mem.get_regime_history(5)
    stats        = mem.signal_stats()

    # Summarise yesterday's signals
    yesterday_sigs = []
    for s in recent_sigs:
        ts = s.generated_at[:10] if s.generated_at else ""
        today = datetime.utcnow().strftime("%Y-%m-%d")
        if ts < today:
            yesterday_sigs.append(s)

    sig_recap = "\n".join(
        f"  {s.signal_id}: {s.instrument} {s.grade} {s.strategy} → {s.outcome or 'OPEN'}"
        for s in yesterday_sigs[:5]
    ) or "  No signals from yesterday"

    regime_trend = "\n".join(
        f"  {r.timestamp[:13]}h: {r.bias}/{r.regime}/{r.vol_regime} ETH=${r.eth_spot:.0f}"
        for r in reversed(regime_hist[-4:])
    ) or "  No recent history"

    headlines = "\n".join(
        f"  • {h}" for h in sentiment.top_headlines[:5]
    ) or "  No recent headlines"

    # Use dashboard state for richer data if available
    try:
        from app.dashboard.app import _dashboard_state
        state = _dashboard_state
        open_trades = state.get("open_trades", 0)
        total_pnl   = state.get("total_pnl_pct", 0)
    except Exception:
        open_trades = 0
        total_pnl   = 0

    now_utc = datetime.now(timezone.utc).strftime("%A, %d %B %Y %H:%M UTC")

    prompt = f"""You are an expert ETH options strategist writing a daily morning briefing for traders.
Date/Time: {now_utc}

=== MARKET DATA ===
ETH Spot: ${eth_spot:,.2f}
DVOL 30d Rank: {dvol_rank:.0f}th percentile
IV/RV Ratio: {iv_rv_ratio:.2f}x
Market Bias: {bias}
Regime: {regime}
Vol Regime: {vol_regime}
Sentiment Score: {sentiment.score:+.0f} ({sentiment.label})
Fear & Greed: {sentiment.fear_greed_value}/100 ({sentiment.fear_greed_class})
24h Price Change: {sentiment.price_change_24h:+.1f}%
7d Price Change: {sentiment.price_change_7d:+.1f}%

=== RECENT HEADLINES ===
{headlines}

=== REGIME TREND (recent scans) ===
{regime_trend}

=== YESTERDAY'S SIGNALS ===
{sig_recap}

=== PORTFOLIO STATE ===
Open Trades: {open_trades}
Total PnL: {total_pnl:+.1f}%
All-time Win Rate: {stats.get('win_rate', 0):.0f}%
Signals in Memory: {stats.get('total', 0)}

=== BRIEFING FORMAT ===
Write a concise daily briefing (max 400 words) with these sections:
📊 Market Overview
⚡ Volatility Environment  
🎯 Strategy Focus Today
⚠️ Key Risks & Events
🔮 AI Outlook

Be specific, actionable, and direct. Use ETH options terminology. No generic disclaimers."""

    try:
        text = await asyncio.wait_for(
            ai.generate(
                prompt,
                max_tokens=600,
                temperature=0.45,
                system="You are a senior ETH options strategist writing a concise daily briefing.",
            ),
            timeout=30,
        )
    except asyncio.TimeoutError:
        log.warning("Daily briefing timed out")
        return None

    if not text:
        return None

    # Store in memory
    mem.add_briefing(text, ai.active_provider or "unknown")
    log.info("Daily briefing generated and stored", provider=ai.active_provider)
    return text


async def get_or_generate_briefing(**kwargs) -> Optional[str]:
    """Return today's cached briefing or generate a new one."""
    from app.ai.ai_memory import get_memory
    existing = get_memory().today_briefing()
    if existing:
        return existing["text"]
    return await generate_daily_briefing(**kwargs)
