"""
app/dashboard/rate_limiter.py

Feature 11 — IP-Based Sliding-Window Rate Limiter
==================================================

Provides a per-IP sliding-window rate limiter as a Flask decorator.
Limits are configurable per endpoint group via environment variables.

Environment variables:
    RATE_LIMIT_DEFAULT   — max requests per window  (default: 60)
    RATE_LIMIT_WINDOW    — window size in seconds    (default: 60)
    RATE_LIMIT_EXPORT    — stricter limit for export endpoints (default: 10)
    RATE_LIMIT_DISABLED  — set to "1" to disable globally (e.g. dev mode)

Usage:
    from app.dashboard.rate_limiter import rate_limit

    @app.route("/api/signals")
    @rate_limit(limit=30, window=60)
    def get_signals():
        ...

Headers returned on every response:
    X-RateLimit-Limit     — max calls allowed in window
    X-RateLimit-Remaining — remaining calls in current window
    X-RateLimit-Reset     — UTC epoch when window resets

On 429:
    {"error": "rate_limit_exceeded", "retry_after": N, "limit": L, "window": W}
"""
from __future__ import annotations

import os
import time
import threading
from collections import defaultdict, deque
from functools import wraps
from typing import Callable, Deque, Dict

from flask import jsonify, request, Response

# ── Defaults from environment ──────────────────────────────────────────────
_DEFAULT_LIMIT  = int(os.environ.get("RATE_LIMIT_DEFAULT", 60))
_DEFAULT_WINDOW = int(os.environ.get("RATE_LIMIT_WINDOW",  60))
_EXPORT_LIMIT   = int(os.environ.get("RATE_LIMIT_EXPORT",  10))
_DISABLED       = os.environ.get("RATE_LIMIT_DISABLED", "").strip() == "1"

# ── In-memory store: {(endpoint, ip): deque[timestamp]} ───────────────────
_store: Dict[tuple, Deque[float]] = defaultdict(deque)
_lock  = threading.Lock()


def _get_client_ip() -> str:
    """Resolve real client IP, respecting X-Forwarded-For."""
    xff = request.headers.get("X-Forwarded-For", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.remote_addr or "unknown"


def _prune_window(timestamps: Deque[float], window: int, now: float) -> None:
    """Remove timestamps older than the sliding window."""
    cutoff = now - window
    while timestamps and timestamps[0] < cutoff:
        timestamps.popleft()


def rate_limit(
    limit: int  = _DEFAULT_LIMIT,
    window: int = _DEFAULT_WINDOW,
    key_prefix: str = "",
) -> Callable:
    """
    Decorator: apply sliding-window rate limit to a Flask route.

    Args:
        limit:      Max requests allowed within ``window`` seconds.
        window:     Window duration in seconds.
        key_prefix: Optional prefix to share a bucket across endpoints.
    """
    def decorator(f: Callable) -> Callable:
        @wraps(f)
        def wrapped(*args, **kwargs):
            if _DISABLED:
                return f(*args, **kwargs)

            ip       = _get_client_ip()
            bucket   = key_prefix or f.__name__
            store_key = (bucket, ip)
            now      = time.monotonic()
            utc_now  = time.time()

            with _lock:
                ts = _store[store_key]
                _prune_window(ts, window, now)

                remaining = limit - len(ts)
                reset_at  = int(utc_now + window)

                if remaining <= 0:
                    retry_after = int(window - (now - ts[0])) + 1
                    resp = jsonify({
                        "error":       "rate_limit_exceeded",
                        "retry_after": retry_after,
                        "limit":       limit,
                        "window":      window,
                    })
                    resp.status_code = 429
                    resp.headers["Retry-After"]        = str(retry_after)
                    resp.headers["X-RateLimit-Limit"]  = str(limit)
                    resp.headers["X-RateLimit-Remaining"] = "0"
                    resp.headers["X-RateLimit-Reset"]  = str(reset_at)
                    return resp

                ts.append(now)
                remaining -= 1

            result = f(*args, **kwargs)

            # Attach rate-limit headers to the actual response
            if isinstance(result, Response):
                resp = result
            else:
                # jsonify result or tuple
                if isinstance(result, tuple):
                    resp = result[0] if isinstance(result[0], Response) else jsonify(result[0])
                else:
                    resp = result

            try:
                resp.headers["X-RateLimit-Limit"]     = str(limit)
                resp.headers["X-RateLimit-Remaining"] = str(remaining)
                resp.headers["X-RateLimit-Reset"]     = str(reset_at)
            except Exception:
                pass

            return resp
        return wrapped
    return decorator


# ── Export-specific limit (stricter) ──────────────────────────────────────
def rate_limit_export() -> Callable:
    """Apply the stricter export rate limit."""
    return rate_limit(limit=_EXPORT_LIMIT, window=_DEFAULT_WINDOW, key_prefix="export")


# ── Admin helpers ──────────────────────────────────────────────────────────

def get_rate_limit_stats() -> dict:
    """
    Return current rate-limit store statistics (for admin/health endpoints).
    Returns a snapshot of active buckets and their current call counts.
    """
    now = time.monotonic()
    result = {}
    with _lock:
        for (bucket, ip), ts in _store.items():
            _prune_window(ts, _DEFAULT_WINDOW, now)
            if ts:
                result[f"{bucket}:{ip}"] = {
                    "calls_in_window": len(ts),
                    "oldest_call_age_s": round(now - ts[0], 1) if ts else 0,
                }
    return {
        "window_seconds": _DEFAULT_WINDOW,
        "default_limit":  _DEFAULT_LIMIT,
        "export_limit":   _EXPORT_LIMIT,
        "disabled":       _DISABLED,
        "active_buckets": len(result),
        "buckets":        result,
    }


def reset_ip(ip: str) -> int:
    """Manually clear all rate-limit buckets for a given IP. Returns cleared count."""
    cleared = 0
    with _lock:
        keys = [k for k in _store if k[1] == ip]
        for k in keys:
            del _store[k]
            cleared += 1
    return cleared
