"""
app/dashboard/extra_routes.py

New dashboard pages:
  GET  /trades          — Paper trades table + close button
  POST /api/trades/<id>/close — Force-close a paper trade
  GET  /settings        — Live settings editor
  POST /api/settings    — Save settings to .env
  GET  /events          — Event calendar UI (add/remove events)
  POST /api/events      — Add event
  DELETE /api/events/<name> — Remove event
  GET  /logs            — Log viewer (tail log files)
  GET  /api/logs        — JSON log lines
  GET  /api/price_history — ETH OHLC last 7 days (for chart)
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, Response, jsonify, request, abort

from app.dashboard.app import _dashboard_state
from app.logger import get_logger

log = get_logger("extra_routes")
UTC = timezone.utc

# ── Shared CSS/Header/Footer helpers ──────────────────────────────────────

_NAV_LINKS = """
<nav style="display:flex;gap:8px;flex-wrap:wrap;">
  <a href="/"        class="nav-lnk">📊 Dashboard</a>
  <a href="/trades"  class="nav-lnk">📋 Trades</a>
  <a href="/events"  class="nav-lnk">📅 Events</a>
  <a href="/settings"class="nav-lnk">⚙ Settings</a>
  <a href="/logs"    class="nav-lnk">🗒 Logs</a>
  <a href="/ai"      class="nav-lnk ai-lnk">🤖 AI</a>
</nav>
"""

_COMMON_CSS = """
<style>
:root{--bg:#060810;--sur:#0d1117;--sur2:#161b27;--bdr:#1e2535;--bdr2:#2a3349;
  --txt:#dde3f0;--mut:#5b6888;--acc:#4af0c8;--acc2:#3b82f6;--neg:#f43f5e;
  --pos:#34d399;--warn:#f59e0b;--r:6px;--mono:'JetBrains Mono',monospace;--sans:'Syne',sans-serif;}
*,*::before,*::after{box-sizing:border-box;margin:0;padding:0;}
body{background:var(--bg);color:var(--txt);font-family:var(--sans);font-size:14px;min-height:100vh;}
body::before{content:'';position:fixed;inset:0;z-index:0;
  background-image:linear-gradient(var(--bdr) 1px,transparent 1px),linear-gradient(90deg,var(--bdr) 1px,transparent 1px);
  background-size:40px 40px;opacity:0.3;pointer-events:none;}
.wrap{position:relative;z-index:1;max-width:1280px;margin:0 auto;padding:24px 20px 60px;}
header{display:flex;align-items:center;justify-content:space-between;margin-bottom:28px;
  padding-bottom:18px;border-bottom:1px solid var(--bdr);flex-wrap:wrap;gap:12px;}
.logo{display:flex;align-items:center;gap:10px;}
.logo-mark{width:32px;height:32px;background:var(--acc);border-radius:7px;display:flex;
  align-items:center;justify-content:center;font-size:16px;box-shadow:0 0 18px rgba(74,240,200,.3);}
.logo-text{font-size:16px;font-weight:800;letter-spacing:-0.02em;}
.logo-text span{color:var(--acc);}
.nav-lnk{padding:5px 11px;background:rgba(255,255,255,.04);border:1px solid var(--bdr);
  border-radius:var(--r);color:var(--mut);font-size:12px;font-weight:600;text-decoration:none;
  transition:all .15s;}
.nav-lnk:hover{background:rgba(74,240,200,.08);border-color:rgba(74,240,200,.3);color:var(--acc);}
.ai-lnk{background:rgba(99,102,241,.12);border-color:rgba(99,102,241,.3);color:#818cf8;}
.page-title{font-size:22px;font-weight:800;margin-bottom:20px;letter-spacing:-0.02em;}
.page-title span{color:var(--acc);}
.card{background:var(--sur);border:1px solid var(--bdr);border-radius:10px;padding:20px 22px;margin-bottom:16px;}
.card-title{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin-bottom:12px;}
table{width:100%;border-collapse:collapse;}
th{text-align:left;font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);
  padding:8px 12px;border-bottom:2px solid var(--bdr2);}
td{padding:9px 12px;border-bottom:1px solid var(--bdr);font-size:13px;vertical-align:middle;}
tr:last-child td{border-bottom:none;}
tr:hover td{background:rgba(255,255,255,.02);}
.pill{display:inline-block;padding:3px 9px;border-radius:4px;font-size:11px;font-weight:700;}
.grade-aplus{background:rgba(74,240,200,.15);color:var(--acc);border:1px solid rgba(74,240,200,.3);}
.grade-a{background:rgba(59,130,246,.15);color:var(--acc2);border:1px solid rgba(59,130,246,.3);}
.grade-b{background:rgba(245,158,11,.15);color:var(--warn);border:1px solid rgba(245,158,11,.3);}
.st-open{background:rgba(74,240,200,.1);color:var(--acc);}
.st-closed{background:rgba(91,104,136,.1);color:var(--mut);}
.pos{color:var(--pos);} .neg{color:var(--neg);}
.btn{display:inline-flex;align-items:center;gap:5px;padding:6px 14px;border:none;border-radius:var(--r);
  font-size:12px;font-weight:700;cursor:pointer;transition:all .15s;}
.btn-danger{background:rgba(244,63,94,.15);color:var(--neg);border:1px solid rgba(244,63,94,.3);}
.btn-danger:hover{background:rgba(244,63,94,.25);}
.btn-primary{background:rgba(74,240,200,.15);color:var(--acc);border:1px solid rgba(74,240,200,.3);}
.btn-primary:hover{background:rgba(74,240,200,.25);}
.btn-sm{padding:4px 10px;font-size:11px;}
code{background:var(--sur2);padding:2px 7px;border-radius:4px;font-family:var(--mono);font-size:12px;color:var(--acc);}
.form-row{display:grid;grid-template-columns:200px 1fr;align-items:center;
  gap:12px;padding:10px 0;border-bottom:1px solid var(--bdr);}
.form-row:last-child{border-bottom:none;}
.form-label{font-size:12px;color:var(--mut);font-weight:600;}
.form-sub{font-size:11px;color:#3d4960;margin-top:3px;}
input[type=text],input[type=number],input[type=email],input[type=password],select,textarea{
  background:var(--sur2);border:1px solid var(--bdr2);border-radius:var(--r);
  color:var(--txt);padding:7px 10px;font-size:13px;font-family:var(--sans);width:100%;}
input:focus,select:focus,textarea:focus{outline:none;border-color:var(--acc);}
.toast{position:fixed;bottom:24px;right:24px;padding:12px 20px;border-radius:8px;font-size:13px;
  font-weight:600;z-index:9999;display:none;animation:slideUp .2s ease;}
.toast.ok{background:#0d2e22;border:1px solid #34d399;color:#34d399;}
.toast.err{background:#2e0d15;border:1px solid #f43f5e;color:#f43f5e;}
@keyframes slideUp{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:translateY(0)}}
.log-wrap{background:#040608;border:1px solid var(--bdr);border-radius:8px;padding:16px;
  max-height:600px;overflow-y:auto;font-family:var(--mono);font-size:12px;line-height:1.7;}
.log-line{display:block;white-space:pre-wrap;word-break:break-all;}
.log-err{color:#f43f5e;} .log-warn{color:#f59e0b;} .log-info{color:#dde3f0;} .log-dbg{color:#5b6888;}
.event-tag{display:inline-block;padding:2px 7px;border-radius:3px;font-size:11px;font-weight:700;
  background:rgba(245,158,11,.15);color:var(--warn);border:1px solid rgba(245,158,11,.3);}
.calendar-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px;}
.cal-card{background:var(--sur);border:1px solid var(--bdr);border-radius:8px;padding:14px 16px;
  position:relative;}
.cal-card .sev-high{border-left:3px solid var(--neg);}
.cal-card .sev-med{border-left:3px solid var(--warn);}
.empty{text-align:center;color:var(--mut);padding:32px;font-size:13px;}
</style>
"""

_HEAD = lambda title: f"""<!DOCTYPE html><html lang="en"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} — ETH Signal Bot</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Syne:wght@400;600;700;800&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
{_COMMON_CSS}</head><body><div class="wrap">
<header>
  <div class="logo">
    <div class="logo-mark">⚡</div>
    <div class="logo-text">ETH<span>Signal</span>Bot</div>
  </div>
  {_NAV_LINKS}
</header>"""

_FOOT = """<div class="toast" id="toast"></div>
<script>
function toast(msg, ok=true){
  const t=document.getElementById('toast');
  t.textContent=msg; t.className='toast '+(ok?'ok':'err'); t.style.display='block';
  setTimeout(()=>{t.style.display='none'},3200);
}
</script>
</div></body></html>"""


# ── ETH Price History (fetched from Binance public API) ───────────────────

async def _fetch_eth_klines(limit: int = 48) -> list:
    """Fetch ETH/USDT 1h klines from Binance. Returns [{t,o,h,l,c,v}]."""
    try:
        import aiohttp
        url = f"https://api.binance.com/api/v3/klines?symbol=ETHUSDT&interval=1h&limit={limit}"
        async with aiohttp.ClientSession() as sess:
            async with sess.get(url, timeout=aiohttp.ClientTimeout(total=6)) as r:
                data = await r.json()
        return [
            {
                "t": datetime.fromtimestamp(d[0] / 1000, UTC).strftime("%m/%d %H:%M"),
                "o": float(d[1]), "h": float(d[2]),
                "l": float(d[3]), "c": float(d[4]),
                "v": float(d[5]),
            }
            for d in data
        ]
    except Exception as exc:
        log.warning("Could not fetch ETH klines", error=str(exc))
        return []


# ── Log file helpers ───────────────────────────────────────────────────────

def _get_log_files() -> list[Path]:
    log_dir = Path(os.environ.get("LOG_DIR", "logs"))
    if not log_dir.exists():
        return []
    files = sorted(log_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[:10]


def _tail_log(path: Path, lines: int = 200) -> list[str]:
    try:
        with open(path, "r", errors="replace") as f:
            all_lines = f.readlines()
        return [l.rstrip() for l in all_lines[-lines:]]
    except Exception:
        return ["[Could not read log file]"]


# ── Events file helpers ───────────────────────────────────────────────────

_EVENTS_FILE = Path(os.environ.get("EVENTS_FILE", "data/events.json"))


def _load_events() -> list[dict]:
    if not _EVENTS_FILE.exists():
        return []
    try:
        return json.loads(_EVENTS_FILE.read_text())
    except Exception:
        return []


def _save_events(events: list[dict]) -> None:
    _EVENTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _EVENTS_FILE.write_text(json.dumps(events, indent=2))


# ── Settings helpers ──────────────────────────────────────────────────────

_ENV_FILE = Path(".env")

# Fields we expose in the settings UI (key, label, type, description)
EDITABLE_SETTINGS = [
    # ── Credentials
    ("TELEGRAM_BOT_TOKEN",  "Telegram Bot Token",     "password", "Bot token from @BotFather"),
    ("TELEGRAM_CHAT_ID",    "Telegram Chat ID",        "text",     "Your channel/chat ID"),
    ("DERIBIT_CLIENT_ID",   "Deribit Client ID",       "text",     "Deribit API key client_id"),
    ("DERIBIT_CLIENT_SECRET","Deribit Client Secret",  "password", "Deribit API key secret"),
    # ── Mode
    ("PAPER_MODE",          "Paper Mode",              "select",   "true/false — disables live orders"),
    ("SCAN_INTERVAL_SECONDS","Scan Interval (s)",      "number",   "Seconds between market scans (30–3600)"),
    ("LOG_LEVEL",           "Log Level",               "select",   "DEBUG / INFO / WARNING / ERROR"),
    # ── Email
    ("EMAIL_NOTIFICATIONS", "Enable Email Alerts",     "select",   "true/false"),
    ("SMTP_HOST",           "SMTP Host",               "text",     "e.g. smtp.gmail.com"),
    ("SMTP_PORT",           "SMTP Port",               "number",   "Usually 587 (TLS) or 465 (SSL)"),
    ("SMTP_USER",           "SMTP Username",           "email",    "Your email address"),
    ("SMTP_PASS",           "SMTP Password",           "password", "App password (not your main password)"),
    ("SMTP_FROM",           "From Address",            "email",    "Sender address (can equal SMTP_USER)"),
    ("EMAIL_TO",            "Recipient Email(s)",      "email",    "Comma-separated email recipients"),
    # ── Webhooks
    ("WEBHOOK_URL",         "Webhook URL",             "text",     "POST target for signal events"),
    ("API_KEY",             "Dashboard API Key",       "password", "Bearer token for /api/* endpoints"),
    # ── Sub-config shortcuts
    ("PORTFOLIO__MAX_CONCURRENT_TRADES","Max Concurrent Trades","number","Default 3"),
    ("PORTFOLIO__DAILY_PREMIUM_CAP_USD","Daily Premium Cap USD","number","Default 500"),
    ("GATE__MIN_SCORE_A_PLUS",          "Min Score A+",          "number","Default 85"),
    ("GATE__MIN_SCORE_A",               "Min Score A",           "number","Default 72"),
]

_SELECT_OPTIONS = {
    "PAPER_MODE":           ["true", "false"],
    "LOG_LEVEL":            ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
    "EMAIL_NOTIFICATIONS":  ["false", "true"],
}


def _read_env() -> dict[str, str]:
    env = {}
    if _ENV_FILE.exists():
        for line in _ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                env[k.strip()] = v.strip().strip('"').strip("'")
    # Overlay from actual os.environ
    for key, _, _, _ in EDITABLE_SETTINGS:
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _write_env(updates: dict[str, str]) -> None:
    """Merge updates into .env file."""
    existing: dict[str, str] = {}
    lines_out: list[str] = []
    touched: set[str] = set()

    if _ENV_FILE.exists():
        for line in _ENV_FILE.read_text().splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                k = stripped.split("=", 1)[0].strip()
                if k in updates:
                    lines_out.append(f'{k}={updates[k]}')
                    touched.add(k)
                    continue
            lines_out.append(line)

    for k, v in updates.items():
        if k not in touched:
            lines_out.append(f'{k}={v}')

    _ENV_FILE.write_text("\n".join(lines_out) + "\n")
    # Also update running process env
    for k, v in updates.items():
        os.environ[k] = v


# ═══════════════════════════════════════════════════════════════════════════
#  Route Registration
# ═══════════════════════════════════════════════════════════════════════════

def register_extra_routes(app: Flask) -> None:  # noqa: C901

    # ══════════════════════════════════════════════════════════════════════
    # /trades — Paper trade dashboard
    # ══════════════════════════════════════════════════════════════════════

    @app.route("/trades")
    def page_trades():
        from app.dashboard.app import _dashboard_state as ds
        state = ds
        perf  = state.get("performance", {})
        port  = state.get("portfolio", {})

        win_rate   = perf.get("win_rate", 0) * 100
        total_pnl  = perf.get("total_pnl_usd", 0.0)
        total_trades = perf.get("total_trades", 0)
        wins       = perf.get("wins", 0)
        losses     = perf.get("losses", 0)
        open_t     = port.get("open_trades", 0)

        pnl_sgn = "+" if total_pnl >= 0 else ""
        pnl_cls = "pos" if total_pnl >= 0 else "neg"
        wr_cls  = "pos" if win_rate >= 50 else "neg"

        html = _HEAD("Trades") + f"""
<h1 class="page-title">📋 Paper <span>Trades</span></h1>

<!-- Summary cards -->
<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:12px;margin-bottom:20px;">
  <div class="card" style="padding:14px 16px;">
    <div style="font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.06em">Total PnL</div>
    <div class="card-val {pnl_cls}" style="font-size:22px;font-weight:800;margin-top:6px;font-family:var(--mono)">{pnl_sgn}${total_pnl:,.2f}</div>
  </div>
  <div class="card" style="padding:14px 16px;">
    <div style="font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.06em">Win Rate</div>
    <div class="card-val {wr_cls}" style="font-size:22px;font-weight:800;margin-top:6px;font-family:var(--mono)">{win_rate:.1f}%</div>
  </div>
  <div class="card" style="padding:14px 16px;">
    <div style="font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.06em">Total Trades</div>
    <div style="font-size:22px;font-weight:800;margin-top:6px;font-family:var(--mono)">{total_trades}</div>
    <div style="font-size:11px;color:var(--mut);margin-top:3px">{wins}W / {losses}L</div>
  </div>
  <div class="card" style="padding:14px 16px;">
    <div style="font-size:11px;color:var(--mut);text-transform:uppercase;letter-spacing:.06em">Open Trades</div>
    <div style="font-size:22px;font-weight:800;margin-top:6px;font-family:var(--mono);color:var(--acc)">{open_t}</div>
  </div>
</div>

<!-- Tabs -->
<div style="display:flex;gap:8px;margin-bottom:16px;">
  <button class="btn btn-primary" onclick="showTab('open')" id="tab-open">Open Trades</button>
  <button class="btn" style="background:rgba(255,255,255,.04);border:1px solid var(--bdr);color:var(--mut);"
          onclick="showTab('closed')" id="tab-closed">Closed Trades</button>
</div>

<!-- Open trades table -->
<div id="pane-open" class="card" style="padding:0;overflow:hidden;">
  <div id="open-trades-body" style="padding:20px 22px;">
    <div class="empty" style="padding:24px;">Loading open trades…</div>
  </div>
</div>

<!-- Closed trades table -->
<div id="pane-closed" class="card" style="padding:0;overflow:hidden;display:none;">
  <div id="closed-trades-body" style="padding:20px 22px;">
    <div class="empty" style="padding:24px;">Loading closed trades…</div>
  </div>
</div>

<script>
function showTab(tab){{
  document.getElementById('pane-open').style.display   = tab==='open'   ? '' : 'none';
  document.getElementById('pane-closed').style.display = tab==='closed' ? '' : 'none';
  document.getElementById('tab-open').className   = 'btn ' + (tab==='open'   ? 'btn-primary':'');
  document.getElementById('tab-closed').className = 'btn ' + (tab==='closed' ? 'btn-primary':'');
  if(tab==='open'  && !window._openLoaded)  loadTrades('open');
  if(tab==='closed'&& !window._closedLoaded) loadTrades('closed');
}}

function gradePill(g){{
  const cls={{'A+':'grade-aplus','A':'grade-a','B':'grade-b'}}[g]||'grade-b';
  return `<span class="pill ${{cls}}">${{g||'?'}}</span>`;
}}
function pnlCell(v){{
  if(v==null) return '<span style="color:var(--mut)">—</span>';
  const cls = v>=0?'pos':'neg', sgn = v>=0?'+':'';
  return `<span class="${{cls}}">${{sgn}}$${{v.toFixed(2)}}</span>`;
}}

async function closeTrade(id){{
  if(!confirm('Force-close trade '+id+'?')) return;
  const r = await fetch('/api/trades/'+id+'/close', {{method:'POST'}});
  const j = await r.json();
  if(r.ok){{ toast('Trade closed ✓'); window._openLoaded=false; loadTrades('open'); }}
  else toast('Error: '+(j.error||r.status), false);
}}

async function loadTrades(status){{
  const el = document.getElementById(status+'-trades-body');
  el.innerHTML = '<div class="empty">Loading…</div>';
  const r = await fetch('/api/trades?status='+status+'&limit=100');
  const trades = await r.json();
  if(!trades.length){{
    el.innerHTML = '<div class="empty">No '+status+' trades</div>';
    return;
  }}
  const cols = status==='open'
    ? ['Grade','Score','Instrument','Strategy','Entry $','Entry At','Action']
    : ['Grade','Score','Instrument','Strategy','Entry $','Exit $','PnL','Outcome','Duration'];
  let html = '<table><tr>'+cols.map(c=>'<th>'+c+'</th>').join('')+'</tr>';
  trades.forEach(t=>{{
    const dur = t.hold_hours ? t.hold_hours.toFixed(1)+'h' : '—';
    if(status==='open'){{
      html+=`<tr>
        <td>${{gradePill(t.grade)}}</td>
        <td style="font-family:var(--mono)">${{(t.score||0).toFixed(1)}}</td>
        <td><code>${{t.instrument_name}}</code></td>
        <td>${{(t.strategy||'—').replace(/_/g,' ')}}</td>
        <td style="font-family:var(--mono)">${{t.entry_price?'$'+t.entry_price.toFixed(4):'—'}}</td>
        <td style="color:var(--mut)">${{t.entry_dt?t.entry_dt.slice(0,19):'—'}}</td>
        <td><button class="btn btn-danger btn-sm" onclick="closeTrade(${{t.id}})">✕ Close</button></td></tr>`;
    }} else {{
      const out = t.outcome;
      const outCls = out==='WIN'?'pos':out==='LOSS'?'neg':'';
      html+=`<tr>
        <td>${{gradePill(t.grade)}}</td>
        <td style="font-family:var(--mono)">${{(t.score||0).toFixed(1)}}</td>
        <td><code>${{t.instrument_name}}</code></td>
        <td>${{(t.strategy||'—').replace(/_/g,' ')}}</td>
        <td style="font-family:var(--mono)">${{t.entry_price?'$'+t.entry_price.toFixed(4):'—'}}</td>
        <td style="font-family:var(--mono)">${{t.exit_price?'$'+t.exit_price.toFixed(4):'—'}}</td>
        <td>${{pnlCell(t.total_pnl_usd)}}</td>
        <td><span class="${{outCls}}" style="font-weight:700">${{out||'—'}}</span></td>
        <td style="color:var(--mut)">${{dur}}</td></tr>`;
    }}
  }});
  html += '</table>';
  el.innerHTML = html;
  if(status==='open') window._openLoaded=true;
  else window._closedLoaded=true;
}}

// Auto-load open trades on start
window._openLoaded = false; window._closedLoaded = false;
loadTrades('open');
// Auto-refresh open trades every 30s
setInterval(()=>{{ if(!document.hidden) {{ window._openLoaded=false; loadTrades('open'); }} }}, 30000);
</script>
""" + _FOOT
        return Response(html, mimetype="text/html")

    # /api/trades — JSON trade list
    @app.route("/api/trades")
    def api_trades():
        status = request.args.get("status", "open").upper()
        limit  = min(int(request.args.get("limit", 100)), 500)
        try:
            from app.database.repository import Repository
            import asyncio
            loop = asyncio.new_event_loop()
            repo = Repository()
            if status == "OPEN":
                trades = loop.run_until_complete(_async_get_open(repo))
            else:
                trades = loop.run_until_complete(_async_get_closed(repo, limit))
            loop.close()
        except Exception as exc:
            log.warning("Could not fetch trades from DB", error=str(exc))
            trades = []
        return jsonify(trades)

    async def _async_get_open(repo):
        await repo.init_db()
        rows = await repo.get_open_trades()
        await repo.close()
        return [_trade_to_dict(r) for r in rows]

    async def _async_get_closed(repo, limit):
        await repo.init_db()
        rows = await repo.get_closed_trades(limit=limit)
        await repo.close()
        return [_trade_to_dict(r) for r in rows]

    # /api/trades/<id>/close — force close paper trade
    @app.route("/api/trades/<int:trade_id>/close", methods=["POST"])
    def api_close_trade(trade_id: int):
        try:
            from app.database.repository import Repository
            from app.utils.time_utils import utcnow
            import asyncio
            loop = asyncio.new_event_loop()

            async def _do_close():
                repo = Repository()
                await repo.init_db()
                async with repo._session() as session:
                    from sqlalchemy import select, update
                    from app.database.models import TradeRecord
                    stmt = (
                        update(TradeRecord)
                        .where(TradeRecord.id == trade_id)
                        .where(TradeRecord.status == "OPEN")
                        .values(
                            status="CLOSED",
                            exit_dt=utcnow(),
                            exit_reason="MANUAL_CLOSE",
                            outcome="BREAKEVEN",
                            pnl_usd=0.0,
                            total_pnl_usd=0.0,
                        )
                    )
                    result = await session.execute(stmt)
                    await session.commit()
                await repo.close()
                return result.rowcount

            rows = loop.run_until_complete(_do_close())
            loop.close()
            if rows == 0:
                return jsonify({"error": "Trade not found or already closed"}), 404
            return jsonify({"ok": True, "trade_id": trade_id})
        except Exception as exc:
            log.error("Failed to close trade", error=str(exc))
            return jsonify({"error": str(exc)}), 500

    # ══════════════════════════════════════════════════════════════════════
    # /settings — Live settings editor
    # ══════════════════════════════════════════════════════════════════════

    @app.route("/settings")
    def page_settings():
        env = _read_env()

        fields_html = ""
        for key, label, ftype, desc in EDITABLE_SETTINGS:
            val = env.get(key, "")
            if ftype == "select":
                opts = _SELECT_OPTIONS.get(key, [])
                opts_html = "".join(
                    f'<option value="{o}" {"selected" if o == val else ""}>{o}</option>'
                    for o in opts
                )
                inp = f'<select name="{key}">{opts_html}</select>'
            elif ftype == "password":
                inp = f'<input type="password" name="{key}" value="{val}" autocomplete="new-password">'
            elif ftype == "number":
                inp = f'<input type="number" name="{key}" value="{val}">'
            elif ftype == "email":
                inp = f'<input type="email" name="{key}" value="{val}">'
            else:
                inp = f'<input type="text" name="{key}" value="{val}">'

            fields_html += f"""
<div class="form-row">
  <div>
    <div class="form-label">{label}</div>
    <code style="font-size:10px;color:var(--mut);background:none;padding:0">{key}</code>
    <div class="form-sub">{desc}</div>
  </div>
  <div>{inp}</div>
</div>"""

        html = _HEAD("Settings") + f"""
<h1 class="page-title">⚙ Live <span>Settings</span></h1>
<div style="margin-bottom:14px;font-size:13px;color:var(--mut);">
  Changes write to <code>.env</code> and take effect immediately for most settings.
  Restart the bot for structural changes (DB URL, scan interval).
</div>

<div class="card">
  <div class="card-title">Application Settings</div>
  <div id="settings-form">
    {fields_html}
  </div>
  <div style="margin-top:18px;display:flex;gap:10px;align-items:center;">
    <button class="btn btn-primary" onclick="saveSettings()">💾 Save Settings</button>
    <button class="btn" style="background:rgba(255,255,255,.04);border:1px solid var(--bdr);color:var(--mut);"
            onclick="testEmail()">📧 Test Email</button>
    <span id="save-status" style="font-size:12px;color:var(--mut);"></span>
  </div>
</div>

<script>
async function saveSettings(){{
  const form = document.getElementById('settings-form');
  const inputs = form.querySelectorAll('input, select, textarea');
  const data = {{}};
  inputs.forEach(el=>{{ if(el.name) data[el.name] = el.value; }});
  const r = await fetch('/api/settings', {{
    method: 'POST',
    headers: {{'Content-Type':'application/json'}},
    body: JSON.stringify(data)
  }});
  const j = await r.json();
  if(r.ok) toast('Settings saved ✓');
  else toast('Save failed: '+(j.error||r.status), false);
}}

async function testEmail(){{
  const r = await fetch('/api/settings/test_email', {{method:'POST'}});
  const j = await r.json();
  if(r.ok) toast('Test email sent — check your inbox ✓');
  else toast('Email test failed: '+(j.error||'not configured'), false);
}}
</script>
""" + _FOOT
        return Response(html, mimetype="text/html")

    @app.route("/api/settings", methods=["POST"])
    def api_save_settings():
        try:
            data = request.get_json(force=True) or {}
            if not isinstance(data, dict):
                return jsonify({"error": "Expected JSON object"}), 400
            # Only allow whitelisted keys
            allowed = {k for k, _, _, _ in EDITABLE_SETTINGS}
            filtered = {k: str(v) for k, v in data.items() if k in allowed}
            _write_env(filtered)
            return jsonify({"ok": True, "saved": list(filtered.keys())})
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @app.route("/api/settings/test_email", methods=["POST"])
    def api_test_email():
        try:
            from app.notifications.email_sender import is_email_configured, send_custom
            if not is_email_configured():
                return jsonify({"error": "Email not configured. Set SMTP_HOST, SMTP_USER, SMTP_PASS, EMAIL_TO and EMAIL_NOTIFICATIONS=true"}), 400
            ok = send_custom(
                "✅ ETH Signal Bot — Email Test",
                "<h2 style='font-family:sans-serif;color:#34d399'>Email is working!</h2>"
                "<p style='font-family:sans-serif;color:#888'>Your ETH Signal Bot email notifications are configured correctly.</p>",
                "ETH Signal Bot — Email test successful.",
            )
            if ok:
                return jsonify({"ok": True})
            return jsonify({"error": "Send failed — check SMTP credentials"}), 500
        except Exception as exc:
            return jsonify({"error": str(exc)}), 500

    @app.route("/api/settings", methods=["GET"])
    def api_get_settings():
        env = _read_env()
        # Mask passwords
        masked = {}
        for key, _, ftype, _ in EDITABLE_SETTINGS:
            v = env.get(key, "")
            masked[key] = "***" if ftype == "password" and v else v
        return jsonify(masked)

    # ══════════════════════════════════════════════════════════════════════
    # /events — Event Calendar UI
    # ══════════════════════════════════════════════════════════════════════

    @app.route("/events")
    def page_events():
        events = _load_events()

        cards_html = ""
        for ev in sorted(events, key=lambda e: e.get("event_time", "")):
            name     = ev.get("name", "Unnamed")
            ev_time  = ev.get("event_time", "?")[:16].replace("T", " ")
            sev      = ev.get("severity", "MEDIUM")
            bef      = ev.get("block_window_hours_before", 2)
            aft      = ev.get("block_window_hours_after", 2)
            sev_cls  = "sev-high" if sev == "HIGH" else "sev-med"
            sev_col  = "var(--neg)" if sev == "HIGH" else "var(--warn)"
            cards_html += f"""
<div class="cal-card" style="border-left:3px solid {sev_col}">
  <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:8px;">
    <div style="font-weight:700;font-size:14px">{name}</div>
    <button class="btn btn-danger btn-sm" onclick="deleteEvent('{name}')">✕</button>
  </div>
  <div style="font-size:12px;color:var(--mut);margin-bottom:6px;">🕐 {ev_time} UTC</div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;">
    <span class="event-tag">{sev}</span>
    <span style="font-size:11px;color:var(--mut);background:var(--sur2);padding:2px 7px;border-radius:3px;">
      Block: -{bef}h / +{aft}h
    </span>
  </div>
</div>"""

        if not cards_html:
            cards_html = '<div class="empty" style="grid-column:1/-1">No events scheduled. Add one below.</div>'

        html = _HEAD("Events") + f"""
<h1 class="page-title">📅 Event <span>Calendar</span></h1>
<div style="font-size:13px;color:var(--mut);margin-bottom:18px;">
  Scheduled events block signal generation within their configured window.
</div>

<div class="calendar-grid" style="margin-bottom:24px;">
  {cards_html}
</div>

<!-- Add event form -->
<div class="card">
  <div class="card-title">Add New Event</div>
  <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
    <div>
      <div class="form-label" style="margin-bottom:5px">Event Name *</div>
      <input type="text" id="ev-name" placeholder="e.g. FOMC Meeting">
    </div>
    <div>
      <div class="form-label" style="margin-bottom:5px">Event Time (UTC) *</div>
      <input type="text" id="ev-time" placeholder="2026-05-01T18:00:00">
    </div>
    <div>
      <div class="form-label" style="margin-bottom:5px">Severity</div>
      <select id="ev-sev">
        <option value="HIGH">HIGH</option>
        <option value="MEDIUM" selected>MEDIUM</option>
        <option value="LOW">LOW</option>
      </select>
    </div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
      <div>
        <div class="form-label" style="margin-bottom:5px">Block Before (h)</div>
        <input type="number" id="ev-bef" value="2" step="0.5" min="0">
      </div>
      <div>
        <div class="form-label" style="margin-bottom:5px">Block After (h)</div>
        <input type="number" id="ev-aft" value="2" step="0.5" min="0">
      </div>
    </div>
  </div>
  <div style="margin-top:14px;">
    <button class="btn btn-primary" onclick="addEvent()">＋ Add Event</button>
  </div>
</div>

<script>
async function addEvent(){{
  const name = document.getElementById('ev-name').value.trim();
  const time = document.getElementById('ev-time').value.trim();
  if(!name||!time){{ toast('Name and time are required', false); return; }}
  const body = {{
    name, event_time: time,
    severity: document.getElementById('ev-sev').value,
    block_window_hours_before: parseFloat(document.getElementById('ev-bef').value)||2,
    block_window_hours_after:  parseFloat(document.getElementById('ev-aft').value)||2,
  }};
  const r = await fetch('/api/events', {{method:'POST', headers:{{'Content-Type':'application/json'}}, body:JSON.stringify(body)}});
  const j = await r.json();
  if(r.ok){{ toast('Event added ✓'); setTimeout(()=>location.reload(), 800); }}
  else toast('Error: '+(j.error||r.status), false);
}}

async function deleteEvent(name){{
  if(!confirm('Remove event "'+name+'"?')) return;
  const r = await fetch('/api/events/'+encodeURIComponent(name), {{method:'DELETE'}});
  if(r.ok){{ toast('Event removed ✓'); setTimeout(()=>location.reload(), 800); }}
  else toast('Delete failed', false);
}}
</script>
""" + _FOOT
        return Response(html, mimetype="text/html")

    @app.route("/api/events", methods=["GET"])
    def api_get_events():
        return jsonify(_load_events())

    @app.route("/api/events", methods=["POST"])
    def api_add_event():
        data = request.get_json(force=True) or {}
        name = str(data.get("name", "")).strip()
        event_time = str(data.get("event_time", "")).strip()
        if not name or not event_time:
            return jsonify({"error": "name and event_time are required"}), 400
        events = _load_events()
        if any(e.get("name") == name for e in events):
            return jsonify({"error": f"Event '{name}' already exists"}), 409
        events.append({
            "name": name,
            "event_time": event_time,
            "severity": str(data.get("severity", "MEDIUM")).upper(),
            "block_window_hours_before": float(data.get("block_window_hours_before", 2.0)),
            "block_window_hours_after":  float(data.get("block_window_hours_after",  2.0)),
        })
        _save_events(events)
        return jsonify({"ok": True})

    @app.route("/api/events/<path:event_name>", methods=["DELETE"])
    def api_delete_event(event_name: str):
        events = _load_events()
        before = len(events)
        events = [e for e in events if e.get("name") != event_name]
        if len(events) == before:
            return jsonify({"error": "Event not found"}), 404
        _save_events(events)
        return jsonify({"ok": True})

    # ══════════════════════════════════════════════════════════════════════
    # /logs — Log viewer
    # ══════════════════════════════════════════════════════════════════════

    @app.route("/logs")
    def page_logs():
        files  = _get_log_files()
        sel    = request.args.get("file", files[0].name if files else "")
        level  = request.args.get("level", "all")
        search = request.args.get("search", "").strip()

        file_opts = "".join(
            f'<option value="{f.name}" {"selected" if f.name == sel else ""}>{f.name}</option>'
            for f in files
        )
        level_opts = "".join(
            f'<option value="{lv}" {"selected" if lv == level else ""}>{lv.upper()}</option>'
            for lv in ["all", "error", "warning", "info", "debug"]
        )

        html = _HEAD("Logs") + f"""
<h1 class="page-title">🗒 Log <span>Viewer</span></h1>

<div style="display:flex;gap:10px;margin-bottom:14px;flex-wrap:wrap;align-items:center;">
  <select id="sel-file" style="width:220px" onchange="loadLogs()">
    {file_opts if file_opts else '<option>No log files found</option>'}
  </select>
  <select id="sel-level" style="width:130px" onchange="loadLogs()">
    {level_opts}
  </select>
  <input type="text" id="search-box" value="{search}" placeholder="Search…"
    style="width:200px" oninput="loadLogs()">
  <button class="btn btn-primary btn-sm" onclick="loadLogs()">🔄 Refresh</button>
  <label style="font-size:12px;color:var(--mut);display:flex;align-items:center;gap:5px;">
    <input type="checkbox" id="auto-tail" checked> Auto-tail
  </label>
  <span id="line-count" style="font-size:11px;color:var(--mut)"></span>
</div>

<div class="log-wrap" id="log-output">
  <span class="log-line log-info">Loading logs…</span>
</div>

<script>
let _tailTimer = null;

function logClass(line){{
  const ll = line.toLowerCase();
  if(ll.includes('error') || ll.includes('critical') || ll.includes('exception'))
    return 'log-err';
  if(ll.includes('warning') || ll.includes('warn'))
    return 'log-warn';
  if(ll.includes('debug'))
    return 'log-dbg';
  return 'log-info';
}}

async function loadLogs(){{
  const file   = document.getElementById('sel-file').value;
  const level  = document.getElementById('sel-level').value;
  const search = document.getElementById('search-box').value.trim();
  if(!file) return;

  const params = new URLSearchParams({{file, level, search, lines:400}});
  const r = await fetch('/api/logs?'+params.toString());
  const j = await r.json();

  const lines = j.lines || [];
  const el    = document.getElementById('log-output');
  el.innerHTML = lines.map(l=>
    `<span class="log-line ${{logClass(l)}}">${{escHtml(l)}}</span>`
  ).join('') || '<span class="log-line log-dbg">No log lines match filter</span>';

  document.getElementById('line-count').textContent = lines.length + ' lines';
  if(document.getElementById('auto-tail').checked)
    el.scrollTop = el.scrollHeight;
}}

function escHtml(s){{
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
}}

loadLogs();
// Auto-refresh every 5s when auto-tail is on
setInterval(()=>{{
  if(document.getElementById('auto-tail').checked && !document.hidden)
    loadLogs();
}}, 5000);
</script>
""" + _FOOT
        return Response(html, mimetype="text/html")

    @app.route("/api/logs")
    def api_logs():
        files   = _get_log_files()
        fname   = request.args.get("file", files[0].name if files else "")
        level   = request.args.get("level", "all").lower()
        search  = request.args.get("search", "").strip().lower()
        max_ln  = min(int(request.args.get("lines", 400)), 2000)

        target = next((f for f in files if f.name == fname), None)
        if not target:
            return jsonify({"lines": [], "error": "File not found"})

        lines = _tail_log(target, lines=max_ln)

        # Filter by level
        if level != "all":
            lines = [l for l in lines if level in l.lower() or
                     (level == "error" and ("critical" in l.lower() or "exception" in l.lower()))]

        # Filter by search
        if search:
            lines = [l for l in lines if search in l.lower()]

        return jsonify({
            "lines": lines[-max_ln:],
            "file":  fname,
            "total": len(lines),
        })

    @app.route("/api/logs/files")
    def api_log_files():
        files = _get_log_files()
        return jsonify([{"name": f.name, "size_kb": round(f.stat().st_size / 1024, 1)} for f in files])

    # ══════════════════════════════════════════════════════════════════════
    # /api/price_history — ETH price for chart
    # ══════════════════════════════════════════════════════════════════════

    @app.route("/api/price_history")
    def api_price_history():
        limit  = min(int(request.args.get("limit", 48)), 200)
        try:
            import asyncio
            loop   = asyncio.new_event_loop()
            klines = loop.run_until_complete(_fetch_eth_klines(limit))
            loop.close()
        except Exception as exc:
            log.warning("Price history fetch failed", error=str(exc))
            klines = []
        return jsonify(klines)


# ── Helper ────────────────────────────────────────────────────────────────

def _trade_to_dict(t) -> dict:
    def _s(v):
        if v is None:
            return None
        if hasattr(v, "isoformat"):
            return v.isoformat()
        return v

    return {
        "id":              t.id,
        "signal_id":       t.signal_id,
        "instrument_name": t.instrument_name,
        "strategy":        t.strategy,
        "grade":           t.grade,
        "score":           t.score,
        "entry_price":     t.entry_price,
        "entry_qty":       t.entry_qty,
        "entry_value_usd": t.entry_value_usd,
        "entry_dt":        _s(t.entry_dt),
        "exit_price":      t.exit_price,
        "exit_qty":        t.exit_qty,
        "exit_dt":         _s(t.exit_dt),
        "exit_reason":     t.exit_reason,
        "pnl_usd":         t.pnl_usd,
        "pnl_pct":         t.pnl_pct,
        "total_pnl_usd":   t.total_pnl_usd,
        "outcome":         t.outcome,
        "hold_hours":      t.hold_hours,
        "status":          t.status,
        "eth_spot_entry":  t.eth_spot_entry,
        "dvol_rank_entry": t.dvol_rank_entry,
        "partial_exit_price": t.partial_exit_price,
        "partial_pnl_usd": t.partial_pnl_usd,
    }
