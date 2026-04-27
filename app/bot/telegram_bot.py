"""
app/bot/telegram_bot.py

Telegram bot core using aiogram v3.
Handles startup, dispatcher setup, and signal sending.
"""
from __future__ import annotations

from typing import List, Optional

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import Message

from app.bot.formatter import format_error, format_signal, format_signal_v8
from app.config import get_config
from app.engine.stage10_signal_gate import SignalOutput
from app.logger import get_logger

log = get_logger("telegram_bot")


class TelegramBot:
    """
    Telegram bot manager.

    Wraps aiogram Bot + Dispatcher with helper methods for
    sending signals and alerts.
    """

    def __init__(self) -> None:
        cfg = get_config()
        self._cfg = cfg
        self._bot: Optional[Bot] = None
        self._dp: Optional[Dispatcher] = None

    async def start(self) -> None:
        """Initialize bot and dispatcher, register handlers."""
        token = (self._cfg.telegram_bot_token or "").strip()
        # Treat empty / placeholder tokens as "disabled" instead of crashing.
        if not token or token.lower() in {
            "your_bot_token_here",
            "changeme",
            "todo",
        }:
            log.warning("No Telegram bot token configured. Bot disabled.")
            return

        try:
            self._bot = Bot(
                token=token,
                default=DefaultBotProperties(parse_mode=ParseMode.MARKDOWN),
            )
        except Exception as e:
            log.warning(
                "Telegram bot token rejected by aiogram. Bot disabled.",
                error=str(e),
            )
            self._bot = None
            self._dp = None
            return

        self._dp = Dispatcher()

        # Register handlers
        from app.bot.handlers_user import register_user_handlers
        from app.bot.handlers_admin import register_admin_handlers
        register_user_handlers(self._dp)
        register_admin_handlers(self._dp)

        log.info("Telegram bot initialized")

    def is_running(self) -> bool:
        """True if the bot has been initialised with a valid token."""
        return self._bot is not None and self._dp is not None

    async def send_signal(self, signal: SignalOutput, ai_suffix: str = "", explanation: Optional[dict] = None) -> bool:
        """Send a formatted signal to the configured Telegram chat."""
        if not self._bot or not self._cfg.telegram_chat_id:
            log.warning("Cannot send signal: bot not initialized or no chat ID")
            return False

        # Use v8 public-proof format with explanation block
        try:
            port = self._cfg.dashboard.port
            text = format_signal_v8(signal, dashboard_port=port, explanation=explanation)
        except Exception:
            text = format_signal(signal)  # fallback to legacy format

        # Append AI analysis if available
        if ai_suffix:
            text = text + "\n" + ai_suffix

        # v5: attach inline keyboard (Details / Backtest / Watch / Dismiss)
        reply_markup = None
        try:
            from app.bot.inline_keyboards import signal_keyboard
            reply_markup = signal_keyboard(signal.signal_id)
        except Exception:
            pass

        try:
            await self._bot.send_message(
                chat_id=self._cfg.telegram_chat_id,
                text=text,
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=reply_markup,
            )
            log.info("Signal sent to Telegram", signal_id=signal.signal_id)
            return True
        except Exception as e:
            log.error("Failed to send signal to Telegram", error=str(e), signal_id=signal.signal_id)
            return False

    async def send_message(self, text: str, chat_id: Optional[str] = None) -> bool:
        """Send a plain message to the chat."""
        if not self._bot:
            return False
        cid = chat_id or self._cfg.telegram_chat_id
        if not cid:
            return False
        try:
            await self._bot.send_message(chat_id=cid, text=text)
            return True
        except Exception as e:
            log.error("Failed to send Telegram message", error=str(e))
            return False

    async def send_error_alert(self, context: str, error: str) -> None:
        """Send an error alert to admin chat IDs."""
        if not self._bot:
            return
        msg = format_error(context, error)
        for admin_id in self._cfg.telegram_admin_ids:
            try:
                await self._bot.send_message(chat_id=admin_id, text=msg)
            except Exception as e:
                log.error("Failed to send error alert", admin_id=admin_id, error=str(e))

    async def start_polling(self) -> None:
        """Start long-polling (blocking). Call in a dedicated task."""
        if not self._dp or not self._bot:
            log.warning("Bot not initialized, skipping polling")
            return
        log.info("Starting Telegram bot polling")
        await self._dp.start_polling(self._bot, allowed_updates=["message", "callback_query"])

    async def stop(self) -> None:
        if self._bot:
            await self._bot.session.close()
            log.info("Telegram bot stopped")
