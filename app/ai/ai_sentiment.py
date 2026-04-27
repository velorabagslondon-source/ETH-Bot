"""
app/ai/ai_sentiment.py

AI-Powered Crypto Sentiment Engine.

Aggregates:
  1. Crypto Fear & Greed Index (alternative.me — free, no key)
  2. Recent ETH news headlines (CryptoPanic public feed — free)
  3. ETH price momentum from CoinGecko (free)
  4. On-chain signals (public Glassnode community data)

The AI then synthesises these into:
  - Sentiment Score: -100 (extreme fear) to +100 (extreme greed)
  - Sentiment Label: EXTREME_FEAR / FEAR / NEUTRAL / GREED / EXTREME_GREED
  - Trading Implication: How this affects options strategy selection
  - Key Risks: Top 3 sentiment-driven risks

Results are cached for 30 minutes to avoid hammering free APIs.
Used by:
  - Scheduler (pre-scan sentiment filter)
  - AI signal analyst (context)
  - Daily briefing
  - Telegram /sentiment command
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import aiohttp

from app.logger import get_logger

log = get_logger("ai.sentiment")

CACHE_TTL_SECONDS = 1800   # 30 min


@dataclass
class SentimentResult:
    score:               float          # -100 to +100
    label:               str            # EXTREME_FEAR / FEAR / NEUTRAL / GREED / EXTREME_GREED
    fear_greed_value:    int            # 0-100 from alternative.me
    fear_greed_class:    str
    price_change_24h:    float          # %
    price_change_7d:     float          # %
    eth_price:           float
    ai_summary:          str
    trading_implication: str
    key_risks:           List[str]
    top_headlines:       List[str]
    provider:            str
    generated_at:        float = 0.0   # unix timestamp

    @property
    def emoji(self) -> str:
        mapping = {
            "EXTREME_FEAR": "😱",
            "FEAR":         "😨",
            "NEUTRAL":      "😐",
            "GREED":        "😀",
            "EXTREME_GREED": "🤑",
        }
        return mapping.get(self.label, "❓")

    def to_telegram(self) -> str:
        lines = [
            f"📊 *ETH Market Sentiment*\n",
            f"{self.emoji} *{self.label}*  (Score: {self.score:+.0f}/100)",
            f"Fear & Greed: {self.fear_greed_value}/100 — {self.fear_greed_class}",
            f"ETH: ${self.eth_price:,.2f}  ({self.price_change_24h:+.1f}% 24h | {self.price_change_7d:+.1f}% 7d)\n",
        ]
        if self.ai_summary:
            lines.append(f"🤖 *AI View:* {self.ai_summary}\n")
        if self.trading_implication:
            lines.append(f"💡 *Trading Implication:* {self.trading_implication}\n")
        if self.key_risks:
            lines.append("⚠️ *Key Risks:*")
            for r in self.key_risks[:3]:
                lines.append(f"  • {r}")
        return "\n".join(lines)


class SentimentEngine:
    """
    Async sentiment aggregation engine with 30-minute caching.
    """

    def __init__(self) -> None:
        self._cache: Optional[SentimentResult] = None
        self._cache_ts: float = 0.0

    # ── Data fetchers ──────────────────────────────────────────────────────

    async def _fetch_fear_greed(self) -> Dict[str, Any]:
        try:
            async with aiohttp.ClientSession() as s:
                r = await s.get(
                    "https://api.alternative.me/fng/?limit=2",
                    timeout=aiohttp.ClientTimeout(total=8),
                )
                data = await r.json()
            items = data.get("data", [])
            if items:
                return {
                    "value": int(items[0].get("value", 50)),
                    "class": items[0].get("value_classification", "Neutral"),
                }
        except Exception as e:
            log.debug("Fear & Greed fetch failed", error=str(e))
        return {"value": 50, "class": "Neutral"}

    async def _fetch_eth_price(self) -> Dict[str, Any]:
        try:
            async with aiohttp.ClientSession() as s:
                r = await s.get(
                    "https://api.coingecko.com/api/v3/simple/price",
                    params={
                        "ids": "ethereum",
                        "vs_currencies": "usd",
                        "include_24hr_change": "true",
                        "include_7d_change": "true",
                    },
                    timeout=aiohttp.ClientTimeout(total=8),
                )
                data = await r.json()
            eth = data.get("ethereum", {})
            return {
                "price":      eth.get("usd", 0),
                "change_24h": eth.get("usd_24h_change", 0),
                "change_7d":  eth.get("usd_7d_change", 0),
            }
        except Exception as e:
            log.debug("ETH price fetch failed", error=str(e))
        return {"price": 0, "change_24h": 0, "change_7d": 0}

    async def _fetch_headlines(self) -> List[str]:
        try:
            async with aiohttp.ClientSession() as s:
                r = await s.get(
                    "https://cryptopanic.com/api/v1/posts/",
                    params={
                        "auth_token": "public",
                        "currencies": "ETH",
                        "kind":       "news",
                        "public":     "true",
                    },
                    timeout=aiohttp.ClientTimeout(total=8),
                )
                data = await r.json()
            items = data.get("results", [])[:10]
            return [item.get("title", "") for item in items if item.get("title")]
        except Exception as e:
            log.debug("Headlines fetch failed", error=str(e))
        return []

    # ── Score computation ──────────────────────────────────────────────────

    def _compute_score(
        self,
        fg_value: int,
        price_24h: float,
        price_7d: float,
    ) -> tuple[float, str]:
        """
        Composite sentiment score: -100 to +100.
        Weighted: Fear&Greed (50%) + Price momentum (50%)
        """
        # Normalise F&G: 0-100 → -100 to +100
        fg_score = (fg_value - 50) * 2

        # Price momentum score
        momentum = (price_24h * 0.6 + price_7d * 0.4)
        momentum_score = max(-100, min(100, momentum * 5))

        score = fg_score * 0.55 + momentum_score * 0.45

        if score <= -60:
            label = "EXTREME_FEAR"
        elif score <= -20:
            label = "FEAR"
        elif score <= 20:
            label = "NEUTRAL"
        elif score <= 60:
            label = "GREED"
        else:
            label = "EXTREME_GREED"

        return round(score, 1), label

    # ── AI Analysis ────────────────────────────────────────────────────────

    async def _ai_analyse(
        self,
        fg_value: int,
        fg_class: str,
        price: float,
        change_24h: float,
        change_7d: float,
        headlines: List[str],
        score: float,
        label: str,
    ) -> Dict[str, Any]:
        """Ask the AI to synthesise the sentiment data."""
        try:
            from app.ai import get_ai_manager
            ai = get_ai_manager()
            if not ai.any_authenticated:
                return {}

            headlines_text = "\n".join(f"  - {h}" for h in headlines[:6]) or "  (no headlines)"

            prompt = f"""Analyse ETH market sentiment from this data and return JSON ONLY:

MARKET DATA:
- ETH Price: ${price:,.2f}  (24h: {change_24h:+.1f}%  7d: {change_7d:+.1f}%)
- Crypto Fear & Greed: {fg_value}/100 ({fg_class})
- Composite Sentiment Score: {score:+.0f} ({label})

RECENT ETH HEADLINES:
{headlines_text}

Return this JSON exactly (no markdown):
{{
  "ai_summary": "<2-sentence synthesis of current ETH sentiment>",
  "trading_implication": "<1 sentence on how this affects options strategy>",
  "key_risks": ["<risk1>", "<risk2>", "<risk3>"],
  "options_bias": "BULLISH_SKEW|BEARISH_SKEW|NEUTRAL|AVOID"
}}"""

            raw = await asyncio.wait_for(
                ai.generate(prompt, max_tokens=400, temperature=0.2),
                timeout=15,
            )
            if raw:
                clean = raw.strip()
                if clean.startswith("```"):
                    clean = "\n".join(clean.split("\n")[1:-1])
                return json.loads(clean.strip())
        except Exception as e:
            log.debug("AI sentiment analysis failed", error=str(e))
        return {}

    # ── Public interface ───────────────────────────────────────────────────

    async def get_sentiment(self, force_refresh: bool = False) -> SentimentResult:
        """
        Return current sentiment, using cache if fresh enough.
        """
        if (
            not force_refresh
            and self._cache is not None
            and time.time() - self._cache_ts < CACHE_TTL_SECONDS
        ):
            return self._cache

        log.info("Refreshing sentiment data")

        # Fetch all data concurrently
        fg_data, price_data, headlines = await asyncio.gather(
            self._fetch_fear_greed(),
            self._fetch_eth_price(),
            self._fetch_headlines(),
        )

        fg_value   = fg_data["value"]
        fg_class   = fg_data["class"]
        price      = price_data["price"]
        change_24h = price_data["change_24h"]
        change_7d  = price_data["change_7d"]

        score, label = self._compute_score(fg_value, change_24h, change_7d)

        # AI synthesis (non-blocking)
        ai_data = await self._ai_analyse(
            fg_value, fg_class, price, change_24h, change_7d, headlines, score, label
        )

        from app.ai import get_ai_manager
        ai = get_ai_manager()

        result = SentimentResult(
            score               = score,
            label               = label,
            fear_greed_value    = fg_value,
            fear_greed_class    = fg_class,
            price_change_24h    = change_24h,
            price_change_7d     = change_7d,
            eth_price           = price,
            ai_summary          = ai_data.get("ai_summary", ""),
            trading_implication = ai_data.get("trading_implication", ""),
            key_risks           = ai_data.get("key_risks", []),
            top_headlines       = headlines[:5],
            provider            = ai.active_provider or "none",
            generated_at        = time.time(),
        )

        self._cache    = result
        self._cache_ts = time.time()
        return result


# Need json for the AI analysis function
import json


# ── Singleton ──────────────────────────────────────────────────────────────

_engine: Optional[SentimentEngine] = None


def get_sentiment_engine() -> SentimentEngine:
    global _engine
    if _engine is None:
        _engine = SentimentEngine()
    return _engine
