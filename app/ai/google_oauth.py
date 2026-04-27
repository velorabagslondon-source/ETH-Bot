"""
app/ai/google_oauth.py

Google OAuth 2.0 Device Authorization Flow for Gemini API.

This allows users to authenticate with their Google account — no API key
required. Works identically to `gcloud auth login` or signing into YouTube
on a smart TV:

  1. App requests a device code from Google
  2. User visits a short URL (e.g. google.com/device) and enters the code
  3. App polls until the user completes the sign-in
  4. App receives access + refresh tokens, stored locally

Tokens are stored at ~/.eth_signal_bot/google_credentials.json and
auto-refreshed on expiry.

Google Console setup (one-time, free):
  1. console.cloud.google.com → New Project
  2. APIs & Services → Enable "Generative Language API"
  3. Credentials → Create OAuth 2.0 Client → Application type: "TVs and Limited Input devices"
  4. Copy Client ID + Secret into dashboard AI settings
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

import aiohttp

from app.logger import get_logger

log = get_logger("ai.google_oauth")

# ── Endpoints ──────────────────────────────────────────────────────────────
DEVICE_AUTH_URL  = "https://oauth2.googleapis.com/device/code"
TOKEN_URL        = "https://oauth2.googleapis.com/token"
REVOKE_URL       = "https://oauth2.googleapis.com/revoke"
GEMINI_BASE      = "https://generativelanguage.googleapis.com/v1beta"

GEMINI_SCOPE     = "https://www.googleapis.com/auth/generative-language"

# Stored credentials path
CRED_FILE = Path.home() / ".eth_signal_bot" / "google_credentials.json"


class GoogleOAuthManager:
    """
    Manages Google OAuth device flow credentials for Gemini API.

    Lifecycle:
      start_device_flow()   → returns {verification_url, user_code, expires_in}
      poll_task runs        → sets _authenticated = True on success
      get_access_token()    → always returns a valid token (auto-refresh)
      revoke()              → clears stored credentials
    """

    def __init__(self, client_id: str = "", client_secret: str = "") -> None:
        self.client_id     = client_id or os.getenv("GOOGLE_CLIENT_ID", "")
        self.client_secret = client_secret or os.getenv("GOOGLE_CLIENT_SECRET", "")

        self._access_token:  Optional[str] = None
        self._refresh_token: Optional[str] = None
        self._expires_at:    float         = 0.0

        self._device_code:        Optional[str] = None
        self._user_code:          Optional[str] = None
        self._verification_url:   Optional[str] = None
        self._polling_interval:   int           = 5
        self._poll_task:          Optional[asyncio.Task] = None

        self._authenticated = False
        self._status        = "unauthenticated"   # unauthenticated / pending / authenticated / error
        self._error_msg:    Optional[str] = None

        self._load()

    # ── Persistence ────────────────────────────────────────────────────────

    def _load(self) -> None:
        if not CRED_FILE.exists():
            return
        try:
            data = json.loads(CRED_FILE.read_text())
            self._refresh_token = data.get("refresh_token")
            self._access_token  = data.get("access_token")
            self._expires_at    = data.get("expires_at", 0.0)
            # Restore client_id/secret if not provided via env
            if not self.client_id:
                self.client_id = data.get("client_id", "")
            if not self.client_secret:
                self.client_secret = data.get("client_secret", "")
            if self._refresh_token:
                self._authenticated = True
                self._status = "authenticated"
                log.info("Google credentials loaded from disk")
        except Exception as exc:
            log.warning("Could not load Google credentials", error=str(exc))

    def _save(self) -> None:
        CRED_FILE.parent.mkdir(parents=True, exist_ok=True)
        CRED_FILE.write_text(json.dumps({
            "refresh_token": self._refresh_token,
            "access_token":  self._access_token,
            "expires_at":    self._expires_at,
            "client_id":     self.client_id,
            "client_secret": self.client_secret,
        }, indent=2))

    # ── Public properties ──────────────────────────────────────────────────

    @property
    def is_authenticated(self) -> bool:
        return self._authenticated and bool(self._refresh_token)

    @property
    def status(self) -> str:
        return self._status

    @property
    def user_code(self) -> Optional[str]:
        return self._user_code

    @property
    def verification_url(self) -> Optional[str]:
        return self._verification_url

    @property
    def error(self) -> Optional[str]:
        return self._error_msg

    def update_credentials(self, client_id: str, client_secret: str) -> None:
        """Update client credentials (called from dashboard settings)."""
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        log.info("Google OAuth credentials updated")

    # ── Device Flow ────────────────────────────────────────────────────────

    async def start_device_flow(self) -> Dict[str, Any]:
        """
        Start the OAuth 2.0 device authorization flow.
        Returns the verification URL and user code to display in the dashboard.
        Raises ValueError if client credentials are not configured.
        """
        if not self.client_id or not self.client_secret:
            raise ValueError(
                "Google OAuth client_id and client_secret must be configured. "
                "See the AI Settings page for setup instructions."
            )

        async with aiohttp.ClientSession() as session:
            resp = await session.post(DEVICE_AUTH_URL, data={
                "client_id": self.client_id,
                "scope":     GEMINI_SCOPE,
            })
            data = await resp.json()

        if "error" in data:
            self._status    = "error"
            self._error_msg = data.get("error_description", data["error"])
            raise ValueError(f"Google device flow error: {self._error_msg}")

        self._device_code      = data["device_code"]
        self._user_code        = data["user_code"]
        self._verification_url = data["verification_url"]
        self._polling_interval = max(data.get("interval", 5), 5)
        self._status           = "pending"
        self._error_msg        = None

        log.info(
            "Google device flow initiated",
            url=self._verification_url,
            code=self._user_code,
        )

        # Cancel any previous poll task
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()

        self._poll_task = asyncio.create_task(
            self._poll_for_token(expires_in=data.get("expires_in", 1800))
        )

        return {
            "verification_url": self._verification_url,
            "user_code":        self._user_code,
            "expires_in":       data.get("expires_in", 1800),
        }

    async def _poll_for_token(self, expires_in: int = 1800) -> None:
        """Background task: poll Google until the user completes sign-in."""
        deadline = time.time() + expires_in

        while time.time() < deadline:
            await asyncio.sleep(self._polling_interval)

            try:
                async with aiohttp.ClientSession() as session:
                    resp = await session.post(TOKEN_URL, data={
                        "client_id":     self.client_id,
                        "client_secret": self.client_secret,
                        "device_code":   self._device_code,
                        "grant_type":    "urn:ietf:params:oauth:grant-type:device_code",
                    })
                    data = await resp.json()

                if "access_token" in data:
                    self._access_token  = data["access_token"]
                    self._refresh_token = data.get("refresh_token")
                    self._expires_at    = time.time() + data.get("expires_in", 3600) - 60
                    self._authenticated = True
                    self._status        = "authenticated"
                    self._save()
                    log.info("Google OAuth: authentication successful ✓")
                    return

                error = data.get("error", "")
                if error == "authorization_pending":
                    continue
                elif error == "slow_down":
                    self._polling_interval += 5
                    continue
                elif error in ("access_denied", "expired_token"):
                    self._status    = "error"
                    self._error_msg = f"Authorization {error.replace('_', ' ')}"
                    log.warning("Google OAuth flow failed", reason=error)
                    return

            except asyncio.CancelledError:
                return
            except Exception as exc:
                log.error("Google OAuth poll error", error=str(exc))
                await asyncio.sleep(10)

        self._status    = "error"
        self._error_msg = "Device code expired — please try again"

    # ── Token Management ───────────────────────────────────────────────────

    async def get_access_token(self) -> Optional[str]:
        """Return a valid access token, refreshing if expired."""
        if time.time() < self._expires_at and self._access_token:
            return self._access_token

        if not self._refresh_token:
            return None

        try:
            async with aiohttp.ClientSession() as session:
                resp = await session.post(TOKEN_URL, data={
                    "client_id":     self.client_id,
                    "client_secret": self.client_secret,
                    "refresh_token": self._refresh_token,
                    "grant_type":    "refresh_token",
                })
                data = await resp.json()

            if "access_token" in data:
                self._access_token = data["access_token"]
                self._expires_at   = time.time() + data.get("expires_in", 3600) - 60
                self._save()
                return self._access_token

            log.warning("Token refresh failed", error=data.get("error"))
            self._authenticated = False
            self._status        = "error"
            self._error_msg     = "Token refresh failed — please re-authenticate"
            return None

        except Exception as exc:
            log.error("Token refresh error", error=str(exc))
            return None

    async def revoke(self) -> None:
        """Revoke credentials and clear local storage."""
        if self._access_token:
            try:
                async with aiohttp.ClientSession() as session:
                    await session.post(REVOKE_URL, params={"token": self._access_token})
            except Exception:
                pass

        self._access_token  = None
        self._refresh_token = None
        self._authenticated = False
        self._status        = "unauthenticated"
        self._error_msg     = None

        if CRED_FILE.exists():
            CRED_FILE.unlink()

        log.info("Google credentials revoked")

    # ── Gemini API Call ────────────────────────────────────────────────────

    async def call_gemini(
        self,
        prompt: str,
        model: str = "gemini-2.0-flash",
        max_tokens: int = 1024,
        temperature: float = 0.3,
    ) -> Optional[str]:
        """
        Send a prompt to Gemini and return the text response.
        Returns None if not authenticated or on error.
        """
        token = await self.get_access_token()
        if not token:
            log.warning("Gemini call skipped — not authenticated")
            return None

        url = f"{GEMINI_BASE}/models/{model}:generateContent"

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature":    temperature,
                "maxOutputTokens": max_tokens,
            },
        }

        try:
            async with aiohttp.ClientSession() as session:
                resp = await session.post(
                    url,
                    json=payload,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=aiohttp.ClientTimeout(total=30),
                )
                data = await resp.json()

            candidates = data.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                if parts:
                    return parts[0].get("text", "").strip()

            log.warning("Gemini returned no candidates", response=data)
            return None

        except Exception as exc:
            log.error("Gemini API call failed", error=str(exc))
            return None

    def status_dict(self) -> dict:
        return {
            "provider":        "gemini",
            "status":          self._status,
            "authenticated":   self._authenticated,
            "user_code":       self._user_code,
            "verification_url": self._verification_url,
            "error":           self._error_msg,
            "client_id_set":   bool(self.client_id),
        }
