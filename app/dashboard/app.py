"""
app/dashboard/app.py

Flask dashboard application.
Drop-in replacement for the FastAPI version.
Same _dashboard_state interface — scheduler calls set_dashboard_state() unchanged.
"""
from __future__ import annotations

import time

from flask import Flask

from app.config import get_config
from app.logger import get_logger

log = get_logger("dashboard")

# Shared state injected by orchestrator (same interface as FastAPI version)
_dashboard_state: dict = {}

# Feature 9: Uptime tracking
_start_time: float = time.time()


def set_dashboard_state(state: dict) -> None:
    global _dashboard_state
    _dashboard_state = state


def create_app() -> Flask:
    cfg = get_config()
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False

    from app.dashboard.routes import register_routes
    register_routes(app)

    from app.dashboard.ai_routes import register_ai_routes
    register_ai_routes(app)

    # Public performance + proof pages (no auth required)
    from app.dashboard.public_routes import register_public_routes
    register_public_routes(app)

    log.info("Flask dashboard created", port=cfg.dashboard.port)
    return app


def run_dashboard(app: Flask) -> None:
    """Run Flask in a thread (use_reloader=False required inside asyncio)."""
    cfg = get_config()
    app.run(
        host=cfg.dashboard.host,
        port=cfg.dashboard.port,
        debug=False,
        use_reloader=False,
    )
