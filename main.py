"""
main.py

ETH Deribit Options Signal Bot — Application Entry Point

Starts:
  1. Database (creates tables)
  2. Deribit client
  3. Telegram bot (polling in background task)
  4. Flask dashboard (background thread)
  5. Scan scheduler (main async loop)

Graceful shutdown on SIGINT/SIGTERM.
"""
from __future__ import annotations

import asyncio
import signal
import sys
import threading

from app.bot.handlers_admin import set_app_state as admin_set_state
from app.bot.handlers_user import set_app_state as user_set_state
from app.bot.telegram_bot import TelegramBot
from app.config import get_config
from app.dashboard.app import create_app, run_dashboard
from app.database.repository import Database
from app.deribit.client import DeribitClient
from app.logger import get_logger, setup_logging
from scheduler import Scheduler


async def run() -> None:
    cfg = get_config()

    # Initialise logging sinks once at startup (idempotent).
    setup_logging(log_level=cfg.log_level, log_dir=cfg.log_dir)
    log = get_logger("main")

    log.info(
        "ETH Signal Bot starting",
        paper_mode=cfg.paper_mode,
        scan_interval=cfg.scan_interval_seconds,
        db_url=cfg.database_url,
    )

    # ── Database ───────────────────────────────────────────────────────────
    db = Database()
    await db.init_db()

    # ── Deribit client ─────────────────────────────────────────────────────
    deribit = DeribitClient()
    await deribit.open()

    # ── Telegram bot ───────────────────────────────────────────────────────
    telegram = TelegramBot()
    await telegram.start()

    # Inject shared state into handlers
    shared_state: dict = {}
    user_set_state(shared_state)
    admin_set_state(shared_state)

    # ── Scheduler ──────────────────────────────────────────────────────────
    scheduler = Scheduler(deribit, db, telegram)

    # ── Dashboard (Flask in background thread) ────────────────────────────
    flask_app = create_app()
    dash_thread = threading.Thread(
        target=run_dashboard,
        args=(flask_app,),
        daemon=True,
        name="flask_dashboard",
    )
    dash_thread.start()

    # ── Graceful shutdown ──────────────────────────────────────────────────
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _signal_handler() -> None:
        log.info("Shutdown signal received")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _signal_handler)
        except (NotImplementedError, RuntimeError):
            pass  # Windows doesn't support add_signal_handler for all signals

    # ── Assemble async tasks ───────────────────────────────────────────────
    tasks: list[asyncio.Task] = []
    stop_task = asyncio.create_task(stop_event.wait(), name="stop_event")

    # Telegram polling (non-blocking background task). Only run if bot is
    # actually initialised, otherwise the task would return immediately and
    # trigger FIRST_COMPLETED below, killing the whole process.
    if telegram.is_running():
        tg_task = asyncio.create_task(
            telegram.start_polling(), name="telegram_polling"
        )
        tasks.append(tg_task)

    # Main scan scheduler
    sched_task = asyncio.create_task(scheduler.run(), name="scheduler")
    tasks.append(sched_task)

    log.info(
        "All services started",
        dashboard=f"http://{cfg.dashboard.host}:{cfg.dashboard.port}",
        paper_mode=cfg.paper_mode,
        telegram_enabled=telegram.is_running(),
    )

    # Wait for stop signal or any task to crash
    done, pending = await asyncio.wait(
        [stop_task, *tasks],
        return_when=asyncio.FIRST_COMPLETED,
    )

    # Surface unexpected task failures in logs before tearing down.
    for finished in done:
        if finished is stop_task:
            continue
        try:
            exc = finished.exception()
        except (asyncio.CancelledError, asyncio.InvalidStateError):
            exc = None
        if exc is not None:
            log.error(
                "Background task crashed",
                task=finished.get_name(),
                error=f"{type(exc).__name__}: {exc}",
            )

    # ── Teardown ───────────────────────────────────────────────────────────
    log.info("Initiating graceful shutdown...")
    await scheduler.stop()

    for task in pending:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    await telegram.stop()
    await deribit.close()
    await db.close()

    log.info("ETH Signal Bot stopped cleanly")


def main() -> None:
    log = get_logger("main")
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    except Exception as e:
        log.exception("Fatal error", error=str(e))
        sys.exit(1)


if __name__ == "__main__":
    main()
