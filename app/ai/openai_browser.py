"""
app/ai/openai_browser.py

OpenAI / ChatGPT browser-based authentication.

Flow:
  1. A local HTTP server starts on 127.0.0.1:9876
  2. The user's browser is opened to OpenAI's authorization URL
  3. After the user logs in, OpenAI redirects back to the local server
  4. The auth code is exchanged for an access token
  5. Token is stored locally and used for OpenAI API calls

Alternatively, users can paste a session token directly from their
browser DevTools (for users who are already logged into ChatGPT).

Token storage: ~/.eth_signal_bot/openai_credentials.json
"""
from __future__ import annotations

import asyncio
import hashlib
import http.server
import json
import os
import secrets
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any, Dict, Optional

import aiohttp

from app.logger import get_logger

log = get_logger("ai.openai_browser")

# ── OpenAI Auth endpoints (Auth0-based) ────────────────────────────────────
OPENAI_AUTH_DOMAIN  = "https://auth.openai.com"
AUTH_URL            = f"{OPENAI_AUTH_DOMAIN}/authorize"
TOKEN_URL           = f"{OPENAI_AUTH_DOMAIN}/oauth/token"
OPENAI_API_BASE     = "https://api.openai.com/v1"

# Public OAuth app client (used by openai.com — treated as public client)
OPENAI_CLIENT_ID    = "pdlLIX2Y72MIl2rhLhTE9VV9bN905kBh"
CALLBACK_PORT       = 9876
REDIRECT_URI        = f"http://127.0.0.1:{CALLBACK_PORT}/callback"

CRED_FILE = Path.home() / ".eth_signal_bot" / "openai_credentials.json"


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    """Minimal HTTP handler to capture OAuth callback."""

    callback_data: Dict[str, str] = {}

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        params = urllib.parse.parse_qs(parsed.query)

        if parsed.path == "/callback":
            code  = params.get("code", [None])[0]
            error = params.get("error", [None])[0]

            if code:
                _CallbackHandler.callback_data["code"] = code
                body = b"""<html><body style="font-family:sans-serif;text-align:center;padding:60px">
                    <h2 style="color:#22c55e">&#10003; Authenticated!</h2>
                    <p>You can close this tab and return to the ETH Signal Bot dashboard.</p>
                    </body></html>"""
            else:
                _CallbackHandler.callback_data["error"] = error or "unknown"
                body = b"""<html><body style="font-family:sans-serif;text-align:center;padding:60px">
                    <h2 style="color:#ef4444">Authentication failed</h2>
                    <p>Please close this tab and try again.</p>
                    </body></html>"""

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass  # Silence access logs


class OpenAIAuthManager:
    """
    Manages OpenAI authentication via browser OAuth callback.

    Two authentication modes:
      1. Browser flow   — opens OpenAI login, captures token via callback
      2. Token paste    — user pastes API key / session token directly in UI
         (for users who already have platform.openai.com access)
    """

    def __init__(self) -> None:
        self._access_token:  Optional[str] = None
        self._refresh_token: Optional[str] = None
        self._expires_at:    float         = 0.0
        self._org_id:        Optional[str] = None

        self._authenticated = False
        self._status        = "unauthenticated"
        self._error_msg:    Optional[str] = None

        self._code_verifier:   Optional[str] = None
        self._state:           Optional[str] = None
        self._server:          Optional[http.server.HTTPServer] = None
        self._server_thread:   Optional[threading.Thread] = None
        self._callback_task:   Optional[asyncio.Task] = None

        self._load()

    # ── Persistence ────────────────────────────────────────────────────────

    def _load(self) -> None:
        if not CRED_FILE.exists():
            return
        try:
            data = json.loads(CRED_FILE.read_text())
            self._access_token  = data.get("access_token")
            self._refresh_token = data.get("refresh_token")
            self._expires_at    = data.get("expires_at", 0.0)
            self._org_id        = data.get("org_id")
            if self._access_token:
                self._authenticated = True
                self._status        = "authenticated"
                log.info("OpenAI credentials loaded from disk")
        except Exception as exc:
            log.warning("Could not load OpenAI credentials", error=str(exc))

    def _save(self) -> None:
        CRED_FILE.parent.mkdir(parents=True, exist_ok=True)
        CRED_FILE.write_text(json.dumps({
            "access_token":  self._access_token,
            "refresh_token": self._refresh_token,
            "expires_at":    self._expires_at,
            "org_id":        self._org_id,
        }, indent=2))

    # ── Properties ─────────────────────────────────────────────────────────

    @property
    def is_authenticated(self) -> bool:
        return self._authenticated and bool(self._access_token)

    @property
    def status(self) -> str:
        return self._status

    @property
    def error(self) -> Optional[str]:
        return self._error_msg

    # ── PKCE Helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _pkce_pair() -> tuple[str, str]:
        verifier = secrets.token_urlsafe(64)
        challenge = hashlib.sha256(verifier.encode()).digest()
        import base64
        challenge_b64 = base64.urlsafe_b64encode(challenge).rstrip(b"=").decode()
        return verifier, challenge_b64

    # ── Browser Flow ───────────────────────────────────────────────────────

    def start_browser_flow(self) -> str:
        """
        Start local callback server and open browser to OpenAI login.
        Returns the authorization URL (also opened in browser automatically).
        """
        _CallbackHandler.callback_data = {}

        self._code_verifier, code_challenge = self._pkce_pair()
        self._state = secrets.token_urlsafe(16)

        # Start local callback server
        self._server = http.server.HTTPServer(("127.0.0.1", CALLBACK_PORT), _CallbackHandler)
        self._server_thread = threading.Thread(
            target=self._server.serve_forever,
            daemon=True,
            name="openai_oauth_callback",
        )
        self._server_thread.start()

        params = {
            "response_type":         "code",
            "client_id":             OPENAI_CLIENT_ID,
            "redirect_uri":          REDIRECT_URI,
            "scope":                 "openid profile email",
            "state":                 self._state,
            "code_challenge":        code_challenge,
            "code_challenge_method": "S256",
        }
        auth_url = AUTH_URL + "?" + urllib.parse.urlencode(params)
        self._status = "pending"

        try:
            webbrowser.open(auth_url)
            log.info("Opened browser for OpenAI authentication", url=auth_url)
        except Exception:
            log.info("Could not auto-open browser", url=auth_url)

        return auth_url

    async def poll_callback(self, timeout: int = 300) -> bool:
        """
        Poll for the OAuth callback code after starting browser flow.
        Returns True if authentication succeeded.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            await asyncio.sleep(2)

            if "code" in _CallbackHandler.callback_data:
                code = _CallbackHandler.callback_data.pop("code")
                self._stop_server()
                success = await self._exchange_code(code)
                return success

            if "error" in _CallbackHandler.callback_data:
                error = _CallbackHandler.callback_data.pop("error")
                self._stop_server()
                self._status    = "error"
                self._error_msg = f"Authorization error: {error}"
                return False

        self._stop_server()
        self._status    = "error"
        self._error_msg = "Authentication timed out"
        return False

    def _stop_server(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server = None

    async def _exchange_code(self, code: str) -> bool:
        """Exchange authorization code for tokens."""
        try:
            async with aiohttp.ClientSession() as session:
                resp = await session.post(TOKEN_URL, json={
                    "grant_type":    "authorization_code",
                    "client_id":     OPENAI_CLIENT_ID,
                    "code":          code,
                    "redirect_uri":  REDIRECT_URI,
                    "code_verifier": self._code_verifier,
                })
                data = await resp.json()

            if "access_token" in data:
                self._access_token  = data["access_token"]
                self._refresh_token = data.get("refresh_token")
                self._expires_at    = time.time() + data.get("expires_in", 3600) - 60
                self._authenticated = True
                self._status        = "authenticated"
                self._save()
                log.info("OpenAI browser auth: success ✓")
                return True

            self._status    = "error"
            self._error_msg = data.get("error_description", data.get("error", "Token exchange failed"))
            log.warning("OpenAI token exchange failed", data=data)
            return False

        except Exception as exc:
            self._status    = "error"
            self._error_msg = str(exc)
            log.error("OpenAI token exchange error", error=str(exc))
            return False

    # ── Token Paste (alternative mode) ────────────────────────────────────

    def set_token_directly(self, token: str, org_id: str = "") -> None:
        """
        Accept a token pasted directly by the user.
        Works with OpenAI API keys (sk-...) or session bearer tokens.
        """
        token = token.strip()
        if not token:
            raise ValueError("Token cannot be empty")

        self._access_token  = token
        self._refresh_token = None
        self._expires_at    = time.time() + (30 * 24 * 3600)   # Assume 30-day TTL
        self._org_id        = org_id.strip() or None
        self._authenticated = True
        self._status        = "authenticated"
        self._save()
        log.info("OpenAI token set directly by user")

    # ── API Calls ──────────────────────────────────────────────────────────

    async def get_access_token(self) -> Optional[str]:
        """Return a valid token. Refresh if expired (only works for OAuth flow, not pasted keys)."""
        if not self._access_token:
            return None

        # Pasted API keys don't expire (we track a fictional expiry but they're actually durable)
        if self._access_token.startswith("sk-"):
            return self._access_token

        if time.time() < self._expires_at:
            return self._access_token

        if not self._refresh_token:
            self._status = "error"
            self._error_msg = "Session expired — please re-authenticate"
            return None

        try:
            async with aiohttp.ClientSession() as session:
                resp = await session.post(TOKEN_URL, json={
                    "grant_type":    "refresh_token",
                    "client_id":     OPENAI_CLIENT_ID,
                    "refresh_token": self._refresh_token,
                })
                data = await resp.json()

            if "access_token" in data:
                self._access_token = data["access_token"]
                self._expires_at   = time.time() + data.get("expires_in", 3600) - 60
                self._save()
                return self._access_token

        except Exception as exc:
            log.error("OpenAI token refresh failed", error=str(exc))

        self._status = "error"
        return None

    async def call_openai(
        self,
        prompt: str,
        model: str = "gpt-4o-mini",
        max_tokens: int = 1024,
        temperature: float = 0.3,
        system: str = "You are an expert ETH options trading analyst.",
    ) -> Optional[str]:
        """
        Send a prompt to OpenAI Chat Completions and return the text response.
        """
        token = await self.get_access_token()
        if not token:
            log.warning("OpenAI call skipped — not authenticated")
            return None

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type":  "application/json",
        }
        if self._org_id:
            headers["OpenAI-Organization"] = self._org_id

        payload = {
            "model":       model,
            "max_tokens":  max_tokens,
            "temperature": temperature,
            "messages": [
                {"role": "system",  "content": system},
                {"role": "user",    "content": prompt},
            ],
        }

        try:
            async with aiohttp.ClientSession() as session:
                resp = await session.post(
                    f"{OPENAI_API_BASE}/chat/completions",
                    json=payload,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=30),
                )
                data = await resp.json()

            if "choices" in data:
                return data["choices"][0]["message"]["content"].strip()

            if "error" in data:
                log.warning("OpenAI error response", error=data["error"])
                # Token may be expired
                if data["error"].get("code") == "invalid_api_key":
                    self._status    = "error"
                    self._error_msg = "Invalid token — please re-authenticate"

            return None

        except Exception as exc:
            log.error("OpenAI API call failed", error=str(exc))
            return None

    async def revoke(self) -> None:
        """Clear stored credentials."""
        self._access_token  = None
        self._refresh_token = None
        self._authenticated = False
        self._status        = "unauthenticated"
        self._error_msg     = None

        if CRED_FILE.exists():
            CRED_FILE.unlink()

        log.info("OpenAI credentials cleared")

    def status_dict(self) -> dict:
        return {
            "provider":      "openai",
            "status":        self._status,
            "authenticated": self._authenticated,
            "error":         self._error_msg,
        }
