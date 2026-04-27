# ETHSignalBot — High Sierra / Python 3.9 compatibility patch

This document lists every change made to `ETHSignalBot_v8_PublicProof` so the
project boots cleanly on **macOS High Sierra 10.13** with the stock
**Python 3.9** interpreter.

The fix was scoped to compatibility, stability and the single-command boot
flow. **No features were removed.** Signal engine, Telegram v8 formatter,
public proof dashboard, signal ledger, analytics, AI integration and alert
manager all still work as designed.

---

## 1. Dependency overhaul (`requirements.txt`)

Original `requirements.txt` had two blockers on Python 3.9 / macOS 10.13:

1. `aiogram==3.4.1` requires `pydantic<2.6`, but the file pinned
   `pydantic==2.7.1` → `pip install` aborted with a SAT solver error.
2. Several packages used at runtime were missing entirely from the file
   (`httpx`, `requests`, `tenacity`, `loguru`, `pandas`, `greenlet`).

Fixes:

| Package | Old | New | Reason |
|---|---|---|---|
| `aiogram` | `3.4.1` | `3.13.1` | Last version that accepts `pydantic 2.4–2.9` and ships pure-Python wheels (`py3-none-any`). |
| `pydantic` | `2.7.1` | `2.7.4` | Same minor, explicit `macosx_10_9_x86_64` wheel. |
| `pydantic-settings` | `2.2.1` | `2.7.0` | Adds the `NoDecode` annotation we now use to keep `TELEGRAM_ADMIN_IDS` as a comma-separated string instead of JSON. |
| `numpy` | implicit | `1.26.4` | Last cp39 wheel for `macosx_10_9_x86_64`. |
| `pandas` | missing | `2.2.2` | cp39 wheel for `macosx_10_9_x86_64`. |
| `httpx` | missing | `0.27.2` | Used by `app/deribit/client.py`. |
| `requests` | missing | `2.32.3` | Used by `app/alerts/alert_manager.py`. |
| `tenacity` | missing | `8.5.0` | Used by `app/deribit/client.py`. |
| `loguru` | missing | `0.7.2` | Used by `app/logger.py`. |
| `greenlet` | missing | `3.0.3` | Required by SQLAlchemy 2.0 async engine. |

Every pin was hand-checked against PyPI to confirm a pre-built
`macosx_10_9_x86_64` wheel exists for cp39 — no source compilation is needed
on High Sierra.

---

## 2. Code fixes

### `app/config.py`
Pydantic-settings 2.x JSON-decodes any field whose annotation is a "complex
type" (e.g. `List[int]`) **before** field validators run, so a value like
`TELEGRAM_ADMIN_IDS=123,456` blew up with `JSONDecodeError`.

Fix: tag the field with `NoDecode` so the existing `parse_admin_ids`
validator handles the string itself.

```python
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

telegram_admin_ids: Annotated[List[int], NoDecode] = Field(default_factory=list)
```

### `app/alerts/alert_manager.py`
Stray `-e ` shell artefact at the end of the file produced
`NameError: name 'e' is not defined` on import. Replaced with a blank line.

### `app/ai/__init__.py`
Used `AIAuthManager | None` (PEP 604) which only works on Python ≥ 3.10.
Added `from __future__ import annotations` and switched to `Optional[...]`.

### `app/dashboard/public_routes.py`
`_HEAD.format(title=...)` blew up because the inlined `_CSS` string contains
many `{...}` CSS rules that Python's `str.format` tried to interpret as
placeholders. Replaced both `.format()` calls with safe `str.replace()` so
the public/proof pages render again.

### `app/logger.py`
Loguru's JSON file sinks were configured with a custom
`format=_json_formatter` callable. Loguru still applies `.format_map()` on
the result, so the literal `{` characters in the JSON output triggered
`KeyError: '"time"'` for every log line. Switched the JSONL sinks to
Loguru's built-in `serialize=True`, which is the documented way to produce
machine-readable structured logs.

### `app/bot/telegram_bot.py`
- `start()` now treats placeholder tokens (`your_bot_token_here`, `changeme`,
  `todo`) as "disabled" instead of raising `aiogram.utils.token.TokenValidationError`.
  This is what lets the bot boot end-to-end without a real Telegram token
  (paper / dev mode).
- Added an `is_running()` helper used by `main.py` to decide whether to
  schedule the long-poll task.

### `main.py`
- Added a real `setup_logging()` call at startup (the function existed in
  `app/logger.py` but was never called → loguru ran with default sinks only).
- Wrapped `stop_event.wait()` in an explicit `asyncio.create_task` to silence
  the Python 3.8+ deprecation warning about passing coroutines to
  `asyncio.wait`.
- The previous code unconditionally added `telegram.start_polling()` to the
  task set. When the bot was disabled, that coroutine returned immediately,
  triggered `FIRST_COMPLETED`, and shut down the entire process within ~50 ms
  of boot. Now the polling task is only scheduled when `telegram.is_running()`
  is true.
- Background tasks that crash (other than `stop_event`) now have their
  exceptions surfaced before teardown.

### `launcher.py`
The original launcher only opened a Tk GUI; on a server / Docker / CI it
failed because there was no display. Re-shaped it into a single-command
launcher with three modes:

```
python launcher.py             # auto: GUI on macOS desktop, headless otherwise
python launcher.py --headless  # CLI / no GUI
python launcher.py --gui       # force the existing Tk GUI
```

Headless mode imports `main.main` in-process (so dashboard, telegram bot
and scheduler all share one event loop) and auto-creates `.env` from
`.env.example` on first run. The Tk GUI code paths are unchanged; the only
extra wrinkle is a small stub class so the module can still import on
Python interpreters built without `_tkinter`.

`ETH_BOT_HEADLESS=1` in the environment also forces headless mode (handy
for `launchctl`, `systemd`, Docker, CI).

### `.env.example`
Expanded to cover every environment variable the codebase consults at
runtime, including the previously-undocumented:

- `ALERT_*` (alert manager thresholds)
- `RATE_LIMIT_*` (dashboard rate limiter)
- `WEBHOOK_URL`, `WEBHOOK_SECRET`
- `API_KEY` (Bearer-token auth for `/api/*`)
- `DATA_DIR`, `LOG_DIR`, `EVENTS_FILE`
- `SMTP_*`, `EMAIL_NOTIFICATIONS`, `EMAIL_TO`
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`
- `ETH_BOT_HEADLESS`

Pydantic's `__` nested syntax is documented inline (e.g.
`GATE__SCORE_THRESHOLD_A_PLUS=90.0`).

---

## 3. How to run

```bash
# 1. Create a Python 3.9 virtual environment
python3.9 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip

# 2. Install dependencies (all pre-built wheels, no compiler needed)
pip install -r requirements.txt

# 3. Configure
cp .env.example .env
# … edit TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, etc.

# 4. Boot everything (dashboard + bot + scheduler) in one command
python launcher.py
```

On a macOS High Sierra desktop this opens the Tk launcher. On a server
without a display, the same command auto-detects the missing `$DISPLAY`
and runs in headless mode (or pass `--headless` explicitly).

Once it boots you should see:

```
Logging initialised
Database initialized
DeribitClient opened
Flask dashboard created
All services started   dashboard=http://0.0.0.0:8080  paper_mode=True
Scheduler started      scan_interval=120
Scan cycle starting    scan_id=scan-...
```

Browse to:

| URL | What it serves |
|---|---|
| `http://localhost:8080/`            | Main operator dashboard |
| `http://localhost:8080/public`      | Public performance dashboard |
| `http://localhost:8080/proof`       | Signal proof ledger (every closed signal) |
| `http://localhost:8080/admin/`      | Admin panel (requires `API_KEY`) |
| `http://localhost:8080/ai`          | AI integration setup |
| `http://localhost:8080/api/health`  | JSON health probe |

---

## 4. Verified at boot

`python launcher.py --headless` was smoke-tested on Python 3.9.21 with the
new `requirements.txt`. All of the following succeed:

- `pip install -r requirements.txt` — clean, no compilation, no version
  conflicts.
- `from app.config import get_config; get_config()` — loads `.env` and parses
  `TELEGRAM_ADMIN_IDS=123,456`.
- 72 internal modules import without `ImportError` / `NameError` /
  `SyntaxError`.
- Database opens, SQLAlchemy schema is created.
- Deribit REST client opens (paper mode — no API keys required).
- Flask dashboard binds to `0.0.0.0:8080`.
- Telegram bot stays gracefully disabled when the token is the
  `your_bot_token_here` placeholder (instead of crashing).
- Scheduler runs full 10-stage scan cycles using live Deribit data.
- `/`, `/public`, `/proof`, `/api/health`, `/api/public/stats`,
  `/api/public/signals` all return `200`.

---

## 5. Limitations / warnings

1. **Real Telegram token required for delivery.** With the placeholder token
   the bot just logs `Bot disabled.` and the scheduler still runs — you'll
   see signals appear on the public dashboard but no Telegram delivery.
   Fill in `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env` to enable.
2. **Live Deribit data still requires internet connectivity.** Some of the
   chart-style endpoints (`get_tradingview_chart_data`) intermittently
   return HTTP 400 for very long time-spans. The scheduler logs the error
   and continues — this is non-fatal but explains the occasional `ERROR`
   line in `logs/`.
3. **Werkzeug dev server.** The Flask dashboard runs on Werkzeug's
   development server (this is unchanged from the original code base). For
   production exposure you should put it behind `gunicorn` / `uvicorn` /
   nginx. For a personal / paper-trading deployment it's fine.
4. **No test suite added.** Per the brief we did not add a new test suite;
   existing modules retain their behaviour. The only "test" performed was
   the boot smoke-test described in §4.
5. **Python 3.9 only.** Some of the runtime dependencies pin transitive
   packages that have dropped 3.9 in their newer releases. If you upgrade
   Python in the future, regenerate `requirements.txt` to pick up the
   newest aiogram / pydantic / numpy combinations.
