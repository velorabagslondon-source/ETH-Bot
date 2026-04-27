"""
app/ai/__init__.py

AI Integration Module for ETH Signal Bot.

Providers:
  - Gemini (Google OAuth 2.0 Device Flow — no API key required)
  - OpenAI / ChatGPT (browser-based OAuth callback)

Usage:
  from app.ai import get_ai_manager
  manager = get_ai_manager()
"""
from __future__ import annotations

from typing import Optional

from app.ai.auth_manager import AIAuthManager

_ai_manager: Optional[AIAuthManager] = None


def get_ai_manager() -> AIAuthManager:
    global _ai_manager
    if _ai_manager is None:
        _ai_manager = AIAuthManager()
    return _ai_manager
