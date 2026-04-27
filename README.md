# ETH Signal Bot — v8 (Public Proof edition)

ETH options-trading signal bot for Deribit. Runs a 10-stage scoring pipeline,
publishes A+/A grade signals through Telegram, and exposes a Flask dashboard
+ public proof ledger.

This branch has been patched for **macOS High Sierra 10.13** + **Python 3.9**.
See [`CHANGES.md`](./CHANGES.md) for the full list of compatibility fixes.

---

## Quickstart

```bash
python3.9 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt

cp .env.example .env
# edit TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_ADMIN_IDS, etc.

python launcher.py
```

That single command boots:

- **Flask dashboard** — `http://localhost:8080`
- **Telegram bot** (long-poll) — only if a real token is set
- **Background scheduler** — runs the full signal pipeline every
  `SCAN_INTERVAL_SECONDS` (default 120 s)

### Run modes

| Command | Behaviour |
|---|---|
| `python launcher.py`              | Auto: Tk GUI on macOS desktop, headless on servers / no `$DISPLAY` |
| `python launcher.py --headless`   | Force CLI mode, no GUI |
| `python launcher.py --gui`        | Force the Tk launcher window |
| `ETH_BOT_HEADLESS=1 python launcher.py` | Same as `--headless` (handy for `launchd`/`systemd`/Docker) |

The launcher auto-creates `.env` from `.env.example` on first run.

---

## Pages

| URL | Purpose |
|---|---|
| `/`            | Operator dashboard (live signals, performance, equity curve) |
| `/public`      | Public performance dashboard |
| `/proof`       | Signal proof ledger — **every** closed signal, wins and losses |
| `/admin/`      | Admin control panel (requires `API_KEY` in `.env`) |
| `/ai`          | Gemini / OpenAI integration setup |
| `/api/health`  | JSON health probe |
| `/api/public/stats`   | JSON stats for `/public` |
| `/api/public/signals` | JSON signals for `/public` |

---

## Configuration

All knobs live in `.env`. Pydantic uses `__` for nested fields, so for
example `GATE__SCORE_THRESHOLD_A_PLUS=92.0` overrides
`config.gate.score_threshold_a_plus`. See `.env.example` for the full
catalogue (≈ 120 settings).

---

## Project layout

```
ETHSignalBot/
├── launcher.py            # single-command entry point (CLI + Tk GUI)
├── main.py                # async bootstrap — DB, Deribit, Telegram, dashboard, scheduler
├── scheduler.py           # 10-stage signal pipeline loop
├── requirements.txt       # High Sierra / Python 3.9 compatible pins
├── .env.example           # all environment variables documented
├── CHANGES.md             # what was fixed for the High Sierra patch
└── app/
    ├── alerts/            # in-process anomaly alerting
    ├── ai/                # Gemini + OpenAI integrations
    ├── analytics/         # PnL attribution, signal heatmap, rolling stats
    ├── bot/               # aiogram 3.x Telegram bot, formatter v8, handlers
    ├── dashboard/         # Flask routes (operator, public, proof, admin, AI)
    ├── database/          # SQLAlchemy 2.0 async + aiosqlite repository
    ├── deribit/           # Deribit REST client
    ├── engine/            # 10 pipeline stages + premium F1–F5 features
    ├── market_data/       # price client, DVOL cache, event calendar
    ├── monitoring/        # process metrics
    ├── notifications/     # SMTP email sender
    ├── tracking/          # signal ledger, paper fill engine, performance tracker
    └── utils/             # webhook dispatcher, time/math helpers
```

---

## License & disclaimer

The dashboards and Telegram messages emitted by this bot are for
**research and educational purposes only**. Nothing here is financial
advice. Cryptocurrency derivatives trading involves substantial risk of
loss; never deploy real capital based on the bot's output without
understanding the strategy yourself.
