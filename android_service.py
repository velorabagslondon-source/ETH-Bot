"""
android_service.py — python-for-android foreground service entrypoint.

This file is referenced from ``buildozer.spec`` like:

    services = botservice:android_service.py:foreground

When Android starts the service (either at app launch or via the Start
button in ``android_main.py``), p4a invokes a fresh Python interpreter
that runs THIS file as ``__main__``. Everything below executes in a
separate process from the Kivy UI.

Responsibilities:
  • Run the bot's existing async main loop (``main.main``) — Telegram bot,
    Flask dashboard on 127.0.0.1:8080, signal scheduler.
  • Write a heartbeat file the UI polls so the user can see "scheduler
    healthy / N signals today" without IPC.
  • Keep stdout/stderr captured into the project's logs/ directory so the
    Android process doesn't drop them on the floor.

Non-Android usage:
  ``python android_service.py`` runs the same entrypoint on Linux/macOS
  for smoke-testing — handy to validate the service lifecycle before
  building the APK.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

# Ensure the bot writes its data into the app's private storage on Android.
# p4a sets ANDROID_PRIVATE to a writable directory inside the APK sandbox.
ANDROID_PRIVATE = os.environ.get("ANDROID_PRIVATE")
if ANDROID_PRIVATE:
    os.chdir(ANDROID_PRIVATE)
    DATA_DIR = Path(ANDROID_PRIVATE) / "data"
    LOG_DIR = Path(ANDROID_PRIVATE) / "logs"
else:
    os.chdir(HERE)
    DATA_DIR = HERE / "data"
    LOG_DIR = HERE / "logs"

DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)
HEARTBEAT_FILE = DATA_DIR / "service_heartbeat.txt"


def _heartbeat_loop(stop_event: threading.Event) -> None:
    """Update the heartbeat file every few seconds for the UI to read."""
    while not stop_event.is_set():
        try:
            HEARTBEAT_FILE.write_text(
                f"running @ {datetime.now(tz=timezone.utc).isoformat(timespec='seconds')}",
                encoding="utf-8",
            )
        except Exception:
            pass
        if stop_event.wait(5.0):
            break


def main() -> None:
    # Logs first so import-time crashes are recorded.
    from app.logger import get_logger, setup_logging  # type: ignore[import-not-found]
    from app.config import get_config  # type: ignore[import-not-found]

    cfg = get_config()
    setup_logging(log_level=cfg.log_level, log_dir=str(LOG_DIR))
    log = get_logger("android_service")
    log.info(
        "Foreground service starting",
        android=bool(ANDROID_PRIVATE),
        data_dir=str(DATA_DIR),
        log_dir=str(LOG_DIR),
    )

    stop_event = threading.Event()
    hb_thread = threading.Thread(
        target=_heartbeat_loop,
        args=(stop_event,),
        name="bot_heartbeat",
        daemon=True,
    )
    hb_thread.start()

    # The bot's main module spins up the dashboard, scheduler, and Telegram bot.
    # It blocks until SIGINT/SIGTERM (which Android delivers when the service
    # is stopped via stopService()).
    try:
        from main import main as bot_main  # type: ignore[import-not-found]
        bot_main()
    except KeyboardInterrupt:
        log.info("Service interrupted by user")
    except Exception as exc:  # pragma: no cover — runtime safety net
        log.exception("Service crashed", error=str(exc))
        # Linger briefly so the heartbeat reflects the crash before exit.
        try:
            HEARTBEAT_FILE.write_text(f"crashed: {exc}", encoding="utf-8")
        except Exception:
            pass
        time.sleep(2)
        raise
    finally:
        stop_event.set()
        try:
            HEARTBEAT_FILE.write_text("stopped", encoding="utf-8")
        except Exception:
            pass
        log.info("Foreground service stopped")


if __name__ == "__main__":
    main()
