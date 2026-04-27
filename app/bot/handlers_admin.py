"""
app/bot/handlers_admin.py

v5 Power Upgrade — Admin Telegram Command Handlers
===================================================

Commands (admin only):
    /admin_help     — full admin command list
    /clear_block    — remove active stress block
    /reload_config  — hot-reload .env without restart
    /pause          — pause signal dispatch (scans continue)
    /resume         — resume signal dispatch
    /broadcast <msg>— send a message to all authorised chat IDs
    /set_threshold <grade> <score>
                    — change signal grade score threshold at runtime
    /thresholds     — display current score thresholds
    /stats          — admin stats: scan count, uptime, DB summary
    /blacklist add <instrument> / list / remove <instrument>
                    — manage instrument blacklist

All admin actions are logged to an in-memory action log
(GET /admin/action_log to retrieve).
"""
from __future__ import annotations

import time
from collections import deque
from datetime import datetime, timezone
from typing import List, Optional

from aiogram import Dispatcher, Router
from aiogram.filters import Command
from aiogram.types import Message

from app.config import get_config
from app.logger import get_logger

log = get_logger("admin_handlers")
UTC = timezone.utc

_app_state: dict = {}

# ── Action log (ring-buffer) ───────────────────────────────────────────────
_action_log: deque = deque(maxlen=500)

# ── Runtime overrides ──────────────────────────────────────────────────────
_trading_paused: bool = False


def set_app_state(state: dict) -> None:
    global _app_state
    _app_state = state


def is_trading_paused() -> bool:
    return _trading_paused


def get_action_log(limit: int = 50) -> List[dict]:
    return list(reversed(list(_action_log)))[:limit]


def _log_action(user_id: int, command: str, detail: str = "") -> None:
    _action_log.append({
        "user_id":   user_id,
        "command":   command,
        "detail":    detail,
        "timestamp": datetime.now(UTC).isoformat(),
    })


def register_admin_handlers(dp: Dispatcher) -> None:  # noqa: C901
    global _trading_paused
    router = Router()
    cfg    = get_config()

    def is_admin(message: Message) -> bool:
        return cfg.is_admin(message.from_user.id) if message.from_user else False

    def _uid(message: Message) -> int:
        return message.from_user.id if message.from_user else 0

    # ── /admin_help ────────────────────────────────────────────────────────
    @router.message(Command("admin_help"))
    async def cmd_admin_help(message: Message) -> None:
        if not is_admin(message):
            await message.answer("⛔ Admin only.")
            return
        await message.answer(
            "*Admin Commands*\n"
            "━━━━━━━━━━━━━━━━━━━━━━\n"
            "/clear\\_block          — Remove stress block\n"
            "/reload\\_config        — Hot-reload .env\n"
            "/pause                 — Pause signal dispatch\n"
            "/resume                — Resume signal dispatch\n"
            "/broadcast <msg>       — Send to all chats\n"
            "/set\\_threshold A+ 85  — Change grade threshold\n"
            "/thresholds            — Show current thresholds\n"
            "/stats                 — Admin stats dashboard\n"
            "/blacklist list        — Show blacklisted instruments\n"
            "/blacklist add <name>  — Add to blacklist\n"
            "/blacklist rm <name>   — Remove from blacklist\n",
            parse_mode="Markdown",
        )

    # ── /clear_block ───────────────────────────────────────────────────────
    @router.message(Command("clear_block"))
    async def cmd_clear_block(message: Message) -> None:
        if not is_admin(message):
            await message.answer("⛔ Admin only.")
            return
        _app_state["stress_blocked"] = False
        _app_state["stress_reason"]  = None
        _log_action(_uid(message), "clear_block")
        log.info("Stress block cleared by admin", user_id=_uid(message))
        await message.answer("✅ Stress block cleared. Pipeline resumes next scan.")

    # ── /reload_config ─────────────────────────────────────────────────────
    @router.message(Command("reload_config"))
    async def cmd_reload(message: Message) -> None:
        if not is_admin(message):
            await message.answer("⛔ Admin only.")
            return
        try:
            from app.config import reload_config
            reload_config()
            _log_action(_uid(message), "reload_config")
            await message.answer("✅ Config reloaded from .env.")
            log.info("Config reloaded via Telegram", user_id=_uid(message))
        except Exception as exc:
            await message.answer(f"❌ Config reload failed: {exc}")

    # ── /pause ─────────────────────────────────────────────────────────────
    @router.message(Command("pause"))
    async def cmd_pause(message: Message) -> None:
        global _trading_paused
        if not is_admin(message):
            await message.answer("⛔ Admin only.")
            return
        _trading_paused = True
        _log_action(_uid(message), "pause")
        log.warning("Signal dispatch PAUSED by admin", user_id=_uid(message))
        await message.answer(
            "⏸️ *Signal dispatch paused.*\n"
            "Scans and analysis continue — signals will NOT be sent.\n"
            "Use /resume to re-enable.",
            parse_mode="Markdown",
        )

    # ── /resume ────────────────────────────────────────────────────────────
    @router.message(Command("resume"))
    async def cmd_resume(message: Message) -> None:
        global _trading_paused
        if not is_admin(message):
            await message.answer("⛔ Admin only.")
            return
        _trading_paused = False
        _log_action(_uid(message), "resume")
        log.info("Signal dispatch RESUMED by admin", user_id=_uid(message))
        await message.answer("▶️ Signal dispatch *resumed*.", parse_mode="Markdown")

    # ── /broadcast ─────────────────────────────────────────────────────────
    @router.message(Command("broadcast"))
    async def cmd_broadcast(message: Message) -> None:
        if not is_admin(message):
            await message.answer("⛔ Admin only.")
            return
        text = (message.text or "").split(maxsplit=1)
        if len(text) < 2 or not text[1].strip():
            await message.answer("Usage: /broadcast <message text>")
            return
        body    = text[1].strip()
        chat_ids = _app_state.get("authorised_chat_ids", [])
        if not chat_ids:
            # Fall back to the configured chat from the bot object
            telegram = _app_state.get("telegram_bot")
            if telegram:
                chat_ids = [telegram.chat_id]
        sent = 0
        for chat_id in chat_ids:
            try:
                from app.bot.telegram_bot import TelegramBot
                telegram = _app_state.get("telegram_bot")
                if telegram:
                    await telegram.send_message(f"📢 *Broadcast*\n{body}")
                    sent += 1
            except Exception as exc:
                log.error("Broadcast failed", chat_id=chat_id, error=str(exc))
        _log_action(_uid(message), "broadcast", detail=body[:80])
        await message.answer(f"📢 Broadcast sent to {sent} chat(s).")

    # ── /set_threshold ─────────────────────────────────────────────────────
    @router.message(Command("set_threshold"))
    async def cmd_set_threshold(message: Message) -> None:
        if not is_admin(message):
            await message.answer("⛔ Admin only.")
            return
        parts = (message.text or "").split()
        # /set_threshold A+ 85   or   /set_threshold B 60
        if len(parts) != 3:
            await message.answer("Usage: /set_threshold <grade> <score>\nExample: /set_threshold A+ 85")
            return
        grade, score_str = parts[1].upper(), parts[2]
        try:
            score = float(score_str)
        except ValueError:
            await message.answer("❌ Score must be a number.")
            return
        if grade not in ("A+", "A", "B"):
            await message.answer("❌ Grade must be A+, A, or B.")
            return
        try:
            from app.dashboard.admin_routes import _overrides, _override_lock
            key_map = {"A+": "gate.score_threshold_aplus", "A": "gate.score_threshold_a", "B": "gate.score_threshold_b"}
            key = key_map[grade]
            with _override_lock:
                _overrides[key] = score
            _log_action(_uid(message), "set_threshold", detail=f"{grade}={score}")
            await message.answer(f"✅ {grade} threshold updated to *{score:.0f}*.", parse_mode="Markdown")
        except Exception as exc:
            await message.answer(f"❌ Failed: {exc}")

    # ── /thresholds ────────────────────────────────────────────────────────
    @router.message(Command("thresholds"))
    async def cmd_thresholds(message: Message) -> None:
        if not is_admin(message):
            await message.answer("⛔ Admin only.")
            return
        cfg_now = get_config()
        gate    = cfg_now.gate
        try:
            from app.dashboard.admin_routes import get_overrides
            overrides = get_overrides()
        except Exception:
            overrides = {}

        lines = [
            "🎯 *Score Thresholds*",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"A+ grade: *{gate.score_threshold_aplus:.0f}*",
            f"A  grade: *{gate.score_threshold_a:.0f}*",
            f"B  grade: *{gate.score_threshold_b:.0f}*",
            f"Max daily signals: *{gate.max_daily_signals}*",
        ]
        if overrides:
            lines += ["", f"⚙️ Active overrides: {len(overrides)}"]
            for k, v in list(overrides.items())[:5]:
                lines.append(f"  `{k}` = {v}")
        await message.answer("\n".join(lines), parse_mode="Markdown")

    # ── /stats ─────────────────────────────────────────────────────────────
    @router.message(Command("stats"))
    async def cmd_stats(message: Message) -> None:
        if not is_admin(message):
            await message.answer("⛔ Admin only.")
            return
        state      = _app_state
        scan_count = state.get("total_scan_count", 0)
        start_ts   = state.get("start_time", time.time())
        uptime_s   = time.time() - start_ts
        h = int(uptime_s // 3600)
        m = int((uptime_s % 3600) // 60)
        signals    = state.get("recent_signals", [])
        open_t     = state.get("open_trades", 0)
        daily_sig  = state.get("daily_signals", 0)
        paused_str = "⏸️ Paused" if _trading_paused else "▶️ Active"

        try:
            from app.alerts.alert_manager import alert_manager
            alert_count = len(alert_manager.get_recent(limit=1000))
        except Exception:
            alert_count = 0

        lines = [
            "📊 *Admin Stats*",
            "━━━━━━━━━━━━━━━━━━━━━━",
            f"Uptime: {h}h {m}m",
            f"Total Scans: {scan_count}",
            f"Dispatch: {paused_str}",
            "",
            f"Signals Cached: {len(signals)}",
            f"Open Trades: {open_t}",
            f"Daily Signals Today: {daily_sig}",
            f"Alerts Fired: {alert_count}",
            f"Action Log Entries: {len(_action_log)}",
        ]
        await message.answer("\n".join(lines), parse_mode="Markdown")

    # ── /blacklist ─────────────────────────────────────────────────────────
    @router.message(Command("blacklist"))
    async def cmd_blacklist(message: Message) -> None:
        if not is_admin(message):
            await message.answer("⛔ Admin only.")
            return
        parts = (message.text or "").split(maxsplit=2)
        # parts[0] = /blacklist, parts[1] = subcommand, parts[2] = arg
        sub = parts[1].lower() if len(parts) > 1 else "list"

        try:
            from app.dashboard.admin_routes import _blacklist
        except Exception as exc:
            await message.answer(f"❌ Cannot access blacklist: {exc}")
            return

        if sub == "list":
            if not _blacklist:
                await message.answer("📋 Blacklist is empty.")
                return
            lines = ["📋 *Blacklisted instruments*"] + [f"  • `{i}`" for i in sorted(_blacklist)]
            await message.answer("\n".join(lines), parse_mode="Markdown")

        elif sub in ("add", "rm", "remove"):
            if len(parts) < 3:
                await message.answer("Usage: /blacklist add <instrument> OR /blacklist rm <instrument>")
                return
            instrument = parts[2].strip().upper()
            if sub == "add":
                _blacklist.add(instrument)
                _log_action(_uid(message), "blacklist_add", detail=instrument)
                await message.answer(f"✅ `{instrument}` added to blacklist.", parse_mode="Markdown")
            else:
                _blacklist.discard(instrument)
                _log_action(_uid(message), "blacklist_rm", detail=instrument)
                await message.answer(f"✅ `{instrument}` removed from blacklist.", parse_mode="Markdown")
        else:
            await message.answer("Unknown subcommand. Use: list | add <name> | rm <name>")

    dp.include_router(router)
