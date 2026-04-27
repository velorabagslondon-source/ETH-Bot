"""
app/bot/inline_keyboards.py

v5 Power Upgrade — Inline Keyboard Builder
==========================================

Produces aiogram InlineKeyboardMarkup objects for interactive Telegram
messages.  Every signal dispatch now includes a keyboard so the user can:
  • 📊 Backtest — instantly run the conservative preset filtered by that
                  signal's grade, bias, and regime
  • ℹ️ Details  — pulls a rich expanded card (vol surface, momentum
                  scores, exit levels) for that specific signal_id
  • 🗑️ Dismiss  — quietly removes the keyboard from the message

Risk cards include a live Refresh button.
Regime cards include a multi-TF alignment grid.

Callback data protocol  (≤64 bytes, pipe-delimited):
    sig_detail|<signal_id>        → handler: cbq_signal_detail
    sig_backtest|<signal_id>      → handler: cbq_signal_backtest
    sig_dismiss|<signal_id>       → handler: cbq_signal_dismiss
    risk_refresh                  → handler: cbq_risk_refresh
    regime_refresh                → handler: cbq_regime_refresh
    watch_add|<signal_id>         → handler: cbq_watch_add
    alert_ack|<alert_rule>        → handler: cbq_alert_ack
"""
from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


def signal_keyboard(signal_id: str) -> InlineKeyboardMarkup:
    """
    3-button row attached to every new signal message.
    Shows Details, Backtest, and Watch buttons.
    """
    sid = signal_id[:16]   # keep callback data well under 64 bytes
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="ℹ️ Details",   callback_data=f"sig_detail|{sid}"),
            InlineKeyboardButton(text="📊 Backtest",  callback_data=f"sig_backtest|{sid}"),
        ],
        [
            InlineKeyboardButton(text="👁 Watch",     callback_data=f"watch_add|{sid}"),
            InlineKeyboardButton(text="🗑️ Dismiss",   callback_data=f"sig_dismiss|{sid}"),
        ],
    ])


def risk_keyboard() -> InlineKeyboardMarkup:
    """Refresh button for /risk responses."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔄 Refresh", callback_data="risk_refresh"),
    ]])


def regime_keyboard() -> InlineKeyboardMarkup:
    """Refresh button for /regime responses."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🔄 Refresh", callback_data="regime_refresh"),
    ]])


def alert_keyboard(rule: str) -> InlineKeyboardMarkup:
    """Acknowledge button for alert messages."""
    rule_short = rule[:20]
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Acknowledge", callback_data=f"alert_ack|{rule_short}"),
    ]])


def confirm_keyboard(confirm_data: str, cancel_data: str = "cancel") -> InlineKeyboardMarkup:
    """Generic confirm / cancel row."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Confirm", callback_data=confirm_data),
        InlineKeyboardButton(text="❌ Cancel",  callback_data=cancel_data),
    ]])
