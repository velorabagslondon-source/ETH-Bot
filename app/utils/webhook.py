"""
app/utils/webhook.py

Feature 10: Webhook Dispatcher

Sends formatted signal alerts to a user-configured WEBHOOK_URL.
Supports Discord embeds, Slack blocks, and generic JSON payloads.

Environment variables:
  WEBHOOK_URL     — full POST URL  (Discord, Slack, or any HTTPS endpoint)
  WEBHOOK_SECRET  — optional secret appended as X-Webhook-Secret header
"""
from __future__ import annotations

import os
from typing import Optional

from app.engine.stage10_signal_gate import SignalOutput
from app.logger import get_logger

log = get_logger("webhook")


async def dispatch_webhook(signal: SignalOutput) -> bool:
    """
    POST signal data to WEBHOOK_URL.
    Returns True on success, False on failure or if no URL configured.
    """
    url = os.environ.get("WEBHOOK_URL", "").strip()
    if not url:
        return False   # webhook not configured — silent skip

    try:
        import aiohttp
    except ImportError:
        log.warning("aiohttp not installed — webhook skipped. Run: pip install aiohttp")
        return False

    payload = _build_payload(signal, url)
    headers = {"Content-Type": "application/json"}

    secret = os.environ.get("WEBHOOK_SECRET", "").strip()
    if secret:
        headers["X-Webhook-Secret"] = secret

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                url,
                json=payload,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status in (200, 204):
                    log.info("Webhook dispatched", signal_id=signal.signal_id,
                             url=url[:40], status=resp.status)
                    return True
                body = await resp.text()
                log.warning("Webhook non-2xx", status=resp.status,
                            body=body[:200], signal_id=signal.signal_id)
                return False
    except Exception as exc:
        log.error("Webhook dispatch failed", error=str(exc),
                  signal_id=signal.signal_id)
        return False


def _build_payload(signal: SignalOutput, url: str) -> dict:
    """
    Auto-detect target platform from the URL and build the right payload shape.
    """
    grade_emoji = {"A+": "🟢", "A": "🔵", "B": "🟡"}.get(signal.grade, "⚪")
    dir_emoji   = {"BULLISH": "📈", "BEARISH": "📉"}.get(signal.bias, "➡️")
    strat_label = signal.strategy.replace("_", " ").title()

    summary = (
        f"{grade_emoji} **ETH Signal {signal.grade}** | `{signal.instrument_name}`\n"
        f"{dir_emoji} {signal.bias} | Score: **{signal.score:.1f}/100**\n"
        f"Entry: `{signal.adjusted_entry_price:.4f} ETH`  "
        f"Stop: `{signal.stop_loss_price:.4f}`  "
        f"T2: `{signal.target_2_price:.4f}`\n"
        f"Strategy: {strat_label} | Regime: `{signal.regime}`\n"
        f"ETH: ${signal.eth_spot:,.0f}  IV: {signal.mark_iv:.1f}%  DVOL Rank: {signal.dvol_rank_30d:.0f}%"
    )

    # ── Discord webhook ────────────────────────────────────────────────────
    if "discord" in url:
        color = {"A+": 0x4AF0C8, "A": 0x3B82F6, "B": 0xF59E0B}.get(signal.grade, 0x888888)
        return {
            "username": "ETH Signal Bot",
            "avatar_url": "https://cryptologos.cc/logos/ethereum-eth-logo.png",
            "embeds": [{
                "title":       f"{grade_emoji} ETH Options Signal — Grade {signal.grade}",
                "description": summary,
                "color":       color,
                "fields": [
                    {"name": "Instrument",   "value": f"`{signal.instrument_name}`",              "inline": True},
                    {"name": "Score",        "value": f"{signal.score:.1f}/100",                 "inline": True},
                    {"name": "Unit Size",    "value": f"${signal.unit_size_usd:.0f}",             "inline": True},
                    {"name": "Strike",       "value": f"${signal.strike:,.0f}",                  "inline": True},
                    {"name": "Expiry",       "value": signal.expiry_str,                         "inline": True},
                    {"name": "Risk/Reward",  "value": f"{signal.risk_reward:.1f}:1",             "inline": True},
                ],
                "footer": {"text": f"Signal ID: {signal.signal_id}"},
            }],
        }

    # ── Slack webhook ──────────────────────────────────────────────────────
    if "slack" in url:
        return {
            "username":   "ETH Signal Bot",
            "icon_emoji": ":zap:",
            "text":       f"{grade_emoji} *ETH Signal {signal.grade}*  `{signal.instrument_name}`",
            "blocks": [
                {"type": "section", "text": {"type": "mrkdwn", "text": summary}},
                {"type": "divider"},
                {"type": "context", "elements": [
                    {"type": "mrkdwn", "text": f"Signal ID: `{signal.signal_id}`"}
                ]},
            ],
        }

    # ── Generic JSON (any other URL) ───────────────────────────────────────
    return {
        "signal_id":      signal.signal_id,
        "grade":          signal.grade,
        "score":          signal.score,
        "instrument":     signal.instrument_name,
        "strategy":       signal.strategy,
        "bias":           signal.bias,
        "regime":         signal.regime,
        "entry_price":    signal.adjusted_entry_price,
        "stop_loss":      signal.stop_loss_price,
        "target_1":       signal.target_1_price,
        "target_2":       signal.target_2_price,
        "eth_spot":       signal.eth_spot,
        "mark_iv":        signal.mark_iv,
        "dvol_rank_30d":  signal.dvol_rank_30d,
        "unit_size_usd":  signal.unit_size_usd,
        "risk_reward":    signal.risk_reward,
        "generated_at":   signal.generated_at.isoformat() if signal.generated_at else None,
        "summary":        summary,
    }
