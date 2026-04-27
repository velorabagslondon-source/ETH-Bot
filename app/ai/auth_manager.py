"""
app/ai/auth_manager.py

Unified AI Authentication Manager.

Orchestrates Gemini (Google OAuth) and OpenAI (browser flow / token paste)
providers, and exposes a single `generate()` interface used by the rest
of the bot.

Provider priority:
  1. Gemini  — if authenticated (preferred, free tier available)
  2. OpenAI  — if authenticated
  3. None    — AI features disabled, bot continues with rule-based signals
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from app.ai.google_oauth import GoogleOAuthManager
from app.ai.openai_browser import OpenAIAuthManager
from app.logger import get_logger

log = get_logger("ai.auth_manager")


class AIAuthManager:
    """
    Central AI provider registry.
    Exposes .gemini and .openai sub-managers plus a unified generate() call.
    """

    def __init__(self) -> None:
        self.gemini = GoogleOAuthManager()
        self.openai = OpenAIAuthManager()

    # ── Active provider ────────────────────────────────────────────────────

    @property
    def active_provider(self) -> Optional[str]:
        if self.gemini.is_authenticated:
            return "gemini"
        if self.openai.is_authenticated:
            return "openai"
        return None

    @property
    def any_authenticated(self) -> bool:
        return self.active_provider is not None

    # ── Unified generate ───────────────────────────────────────────────────

    async def generate(
        self,
        prompt: str,
        max_tokens: int = 1024,
        temperature: float = 0.3,
        system: str = "You are an expert ETH options and derivatives trading analyst.",
        prefer: Optional[str] = None,
    ) -> Optional[str]:
        """
        Send prompt to the active AI provider and return the text response.

        Args:
            prompt:      The user prompt.
            max_tokens:  Maximum response length.
            temperature: Sampling temperature (lower = more deterministic).
            system:      System context (used by OpenAI; embedded in prompt for Gemini).
            prefer:      Override provider selection ("gemini" | "openai").

        Returns:
            Text response, or None if no provider is available / on error.
        """
        provider = prefer or self.active_provider
        if provider is None:
            return None

        if provider == "gemini" and self.gemini.is_authenticated:
            full_prompt = f"{system}\n\n{prompt}" if system else prompt
            return await self.gemini.call_gemini(
                full_prompt,
                max_tokens=max_tokens,
                temperature=temperature,
            )

        if provider == "openai" and self.openai.is_authenticated:
            return await self.openai.call_openai(
                prompt,
                max_tokens=max_tokens,
                temperature=temperature,
                system=system,
            )

        return None

    # ── Status ─────────────────────────────────────────────────────────────

    def status_dict(self) -> Dict[str, Any]:
        return {
            "active_provider": self.active_provider,
            "any_authenticated": self.any_authenticated,
            "providers": {
                "gemini": self.gemini.status_dict(),
                "openai": self.openai.status_dict(),
            },
        }
