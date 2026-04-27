"""
app/logger.py

Centralised logging configuration using Loguru.

Features:
  - Human-readable console sink (coloured, dev-friendly)
  - Structured JSON sink for production log files (machine-parseable)
  - Per-module child loggers with consistent naming
  - Log rotation (daily, max 30 days retention)
  - Separate error log file for quick triage
  - Contextual binding support (signal_id, stage, instrument)

Usage:
    from app.logger import get_logger
    log = get_logger("signal_engine")
    log.info("Candidate evaluated", score=87.3, grade="A")

    # Bind context for a block of code
    with log.contextualize(signal_id="ETH-2026-04-001"):
        log.info("Signal transmitted")
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Optional

from loguru import logger


# ---------------------------------------------------------------------------
# Loguru ↔ stdlib bridge
# (Captures warnings from httpx, sqlalchemy, aiogram, etc.)
# ---------------------------------------------------------------------------


class _InterceptHandler(logging.Handler):
    """
    Redirect all stdlib logging records into Loguru.
    Install once during setup_logging().
    """

    def emit(self, record: logging.LogRecord) -> None:
        # Find caller from the logging call stack
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = str(record.levelno)

        frame, depth = sys._getframe(6), 6
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back  # type: ignore[assignment]
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(
            level, record.getMessage()
        )


# ---------------------------------------------------------------------------
# JSON formatter
# ---------------------------------------------------------------------------


def _json_formatter(record: dict) -> str:
    """
    Produce a single-line JSON log entry for the file sink.
    Fields: time, level, name, message, + any extra bound context.
    """
    import json

    payload: dict = {
        "time": record["time"].isoformat(),
        "level": record["level"].name,
        "logger": record["name"],
        "message": record["message"],
        "module": record["module"],
        "function": record["function"],
        "line": record["line"],
    }

    # Append any extra key=value items bound via .bind() or .contextualize()
    if record["extra"]:
        payload["context"] = record["extra"]

    if record["exception"] is not None:
        import traceback

        payload["exception"] = "".join(
            traceback.format_exception(*record["exception"])
        )

    return json.dumps(payload, default=str) + "\n"


# ---------------------------------------------------------------------------
# Public setup function
# ---------------------------------------------------------------------------

_is_configured = False


def setup_logging(
    log_level: str = "INFO",
    log_dir: str = "logs",
    json_logs: bool = True,
    console_logs: bool = True,
) -> None:
    """
    Configure Loguru sinks. Call once at application startup (main.py).

    Args:
        log_level:    Minimum level for all sinks (DEBUG/INFO/WARNING/ERROR).
        log_dir:      Directory for log files. Created if it does not exist.
        json_logs:    Write structured JSON log files.
        console_logs: Write coloured output to stderr.
    """
    global _is_configured

    if _is_configured:
        return

    log_path = Path(log_dir)
    log_path.mkdir(parents=True, exist_ok=True)

    # Remove Loguru's default stderr handler
    logger.remove()

    # ── Console sink (human-readable, coloured) ───────────────────────────
    if console_logs:
        console_format = (
            "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
            "<level>{level: <8}</level> | "
            "<cyan>{name}</cyan>:<cyan>{line}</cyan> | "
            "{message}"
            "{extra}"
        )
        logger.add(
            sys.stderr,
            format=console_format,
            level=log_level,
            colorize=True,
            backtrace=True,
            diagnose=True,
            enqueue=False,
        )

    # ── JSON file sink (structured, rotated daily) ────────────────────────
    # Loguru's `serialize=True` produces a single-line JSON record per entry,
    # which is what we want for the JSONL files. Using a custom `format=`
    # callable would require returning a Python format-string (Loguru applies
    # `.format_map(record)` on the result), so a hand-rolled JSON string
    # blows up on the literal `{`/`}` braces it contains.
    if json_logs:
        logger.add(
            log_path / "app_{time:YYYY-MM-DD}.jsonl",
            level=log_level,
            rotation="00:00",        # new file each midnight UTC
            retention="30 days",
            compression="gz",
            serialize=True,
            enqueue=True,            # async-safe
            backtrace=False,
            diagnose=False,
        )

        # Separate ERROR-and-above file for fast triage
        logger.add(
            log_path / "errors_{time:YYYY-MM-DD}.jsonl",
            level="ERROR",
            rotation="00:00",
            retention="60 days",
            compression="gz",
            serialize=True,
            enqueue=True,
            backtrace=True,
            diagnose=True,
        )

    # ── Intercept stdlib logging ──────────────────────────────────────────
    logging.basicConfig(handlers=[_InterceptHandler()], level=0, force=True)
    for noisy_lib in ("httpx", "httpcore", "aiogram", "sqlalchemy.engine"):
        logging.getLogger(noisy_lib).setLevel(logging.WARNING)

    _is_configured = True

    logger.info(
        "Logging initialised",
        log_level=log_level,
        log_dir=str(log_path.resolve()),
        json_logs=json_logs,
    )


# ---------------------------------------------------------------------------
# Named child loggers
# ---------------------------------------------------------------------------

# Module name → logger name map (pure documentation — any string is valid)
_LOGGER_NAMES = {
    "config": "config",
    "scheduler": "scheduler",
    "deribit": "deribit.client",
    "deribit_ws": "deribit.ws",
    "price_client": "market_data.price",
    "dvol_cache": "market_data.dvol",
    "event_calendar": "market_data.events",
    "signal_engine": "engine.signal",
    "stage0": "engine.stage0_event",
    "stage1": "engine.stage1_filter",
    "stage2": "engine.stage2_vol",
    "stage3": "engine.stage3_eth",
    "stage4": "engine.stage4_regime",
    "stage5": "engine.stage5_em",
    "stage6": "engine.stage6_strategy",
    "stage6b": "engine.stage6b_timing",
    "stage7": "engine.stage7_scoring",
    "stage8": "engine.stage8_exit",
    "stage9": "engine.stage9_portfolio",
    "stage10": "engine.stage10_gate",
    "outcome_labeler": "tracking.outcome",
    "performance": "tracking.performance",
    "calibration": "tracking.calibration",
    "paper_fill": "tracking.paper_fill",
    "telegram_bot": "bot.telegram",
    "user_handlers": "bot.user",
    "admin_handlers": "bot.admin",
    "formatter": "bot.formatter",
    "dashboard": "dashboard",
    "database": "database",
}


def get_logger(name: str) -> "logger.__class__":
    """
    Return a Loguru logger bound with the given name.

    Example:
        log = get_logger("signal_engine")
        log.info("Scan started", instruments_count=312)

    The name will appear in console output and JSON log 'logger' field.
    Uses the canonical name from _LOGGER_NAMES if registered, else uses raw name.
    """
    canonical = _LOGGER_NAMES.get(name, name)
    return logger.bind(name=canonical)


def get_stage_logger(stage: int, name: str) -> "logger.__class__":
    """
    Convenience for engine stage loggers with both stage number and name.

    Example:
        log = get_stage_logger(7, "scoring")
        log.debug("Component scored", component="directional_edge", pts=14.2)
    """
    return logger.bind(name=f"engine.stage{stage}.{name}", stage=stage)


# ---------------------------------------------------------------------------
# Context manager helpers
# ---------------------------------------------------------------------------


class SignalLogContext:
    """
    Context manager that binds signal_id to all log calls within a block.

    Usage:
        async with SignalLogContext("ETH-2026-04-001"):
            log.info("Processing signal")   # automatically tagged
    """

    def __init__(self, signal_id: str, instrument: Optional[str] = None) -> None:
        self.signal_id = signal_id
        self.instrument = instrument
        self._token: Optional[object] = None

    def __enter__(self) -> "SignalLogContext":
        context: dict = {"signal_id": self.signal_id}
        if self.instrument:
            context["instrument"] = self.instrument
        self._token = logger.contextualize(**context).__enter__()
        return self

    def __exit__(self, *args: object) -> None:
        if self._token is not None:
            self._token.__exit__(*args)  # type: ignore[union-attr]


class ScanLogContext:
    """
    Context manager that binds a scan_id to all log calls within a scan cycle.

    Usage:
        async with ScanLogContext(scan_id="scan-1234"):
            ...
    """

    def __init__(self, scan_id: str) -> None:
        self.scan_id = scan_id
        self._ctx: Optional[object] = None

    def __enter__(self) -> "ScanLogContext":
        self._ctx = logger.contextualize(scan_id=self.scan_id).__enter__()
        return self

    def __exit__(self, *args: object) -> None:
        if self._ctx is not None:
            self._ctx.__exit__(*args)  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Module-level convenience logger (for imports that don't want setup overhead)
# ---------------------------------------------------------------------------

log = get_logger("app")
