"""
app/dashboard/public_routes.py

Public-facing pages — no auth required.

Routes:
  GET /public  — Live performance dashboard (stats + equity curve + last 50 signals)
  GET /proof   — Signal proof ledger (every closed signal, no hiding losers)
  GET /api/public/stats   — JSON stats for embedding / widgets
  GET /api/public/signals — JSON last 50 signals

macOS 10.13 / Python 3.9 compatible — plain HTML/CSS/JS, no heavy frameworks.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List

from flask import Flask, Response, jsonify

from app.logger import get_logger

log = get_logger("public_routes")
UTC = timezone.utc

# ── CSS shared with existing dashboard style ───────────────────────────────

_CSS = """
<style>
:root{--bg:#060810;--sur:#0d1117;--sur2:#161b27;--bdr:#1e2535;--bdr2:#2a3349;
  --txt:#dde3f0;--mut:#5b6888;--acc:#4af0c8;--acc2:#3b82f6;--neg:#f43f5e;
  --pos:#34d399;--warn:#f59e0b;--r:6px;--mono:'JetBrains Mono',monospace;--sans:'Syne',sans-serif;}
*,*::before,*::after{box-sizing:border-box;margin:0;padding:0;}
body{background:var(--bg);color:var(--txt);font-family:var(--sans);font-size:14px;min-height:100vh;}
body::before{content:'';position:fixed;inset:0;z-index:0;
  background-image:linear-gradient(var(--bdr) 1px,transparent 1px),linear-gradient(90deg,var(--bdr) 1px,transparent 1px);
  background-size:40px 40px;opacity:0.25;pointer-events:none;}
.wrap{position:relative;z-index:1;max-width:1200px;margin:0 auto;padding:24px 20px 60px;}
header{display:flex;align-items:center;justify-content:space-between;margin-bottom:28px;
  padding-bottom:16px;border-bottom:1px solid var(--bdr);flex-wrap:wrap;gap:12px;}
.logo{display:flex;align-items:center;gap:10px;}
.logo-mark{width:32px;height:32px;background:var(--acc);border-radius:7px;display:flex;
  align-items:center;justify-content:center;font-size:16px;box-shadow:0 0 18px rgba(74,240,200,.3);}
.logo-text{font-size:16px;font-weight:800;letter-spacing:-0.02em;}
.logo-text span{color:var(--acc);}
nav{display:flex;gap:8px;flex-wrap:wrap;}
.nav-lnk{padding:5px 11px;background:rgba(255,255,255,.04);border:1px solid var(--bdr);
  border-radius:var(--r);color:var(--mut);font-size:12px;font-weight:600;text-decoration:none;transition:all .15s;}
.nav-lnk:hover,.nav-lnk.active{background:rgba(74,240,200,.08);border-color:rgba(74,240,200,.3);color:var(--acc);}
.page-title{font-size:22px;font-weight:800;margin-bottom:4px;letter-spacing:-0.02em;}
.page-title span{color:var(--acc);}
.page-sub{color:var(--mut);font-size:13px;margin-bottom:24px;}
.grid{display:grid;gap:16px;}
.grid-4{grid-template-columns:repeat(4,1fr);}
.grid-2{grid-template-columns:repeat(2,1fr);}
@media(max-width:700px){.grid-4,.grid-2{grid-template-columns:1fr 1fr;}}
@media(max-width:400px){.grid-4,.grid-2{grid-template-columns:1fr;}}
.stat-card{background:var(--sur);border:1px solid var(--bdr);border-radius:10px;padding:18px 20px;}
.stat-label{font-size:11px;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin-bottom:8px;}
.stat-value{font-size:28px;font-weight:800;letter-spacing:-0.03em;}
.stat-sub{font-size:12px;color:var(--mut);margin-top:4px;}
.pos{color:var(--pos);}
.neg{color:var(--neg);}
.warn{color:var(--warn);}
.acc{color:var(--acc);}
.section{background:var(--sur);border:1px solid var(--bdr);border-radius:10px;padding:20px 22px;margin-bottom:16px;}
.section-title{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin-bottom:16px;
  display:flex;align-items:center;gap:8px;}
.section-title::after{content:'';flex:1;height:1px;background:var(--bdr);}
table{width:100%;border-collapse:collapse;}
th{text-align:left;font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);
  padding:8px 12px;border-bottom:2px solid var(--bdr2);}
td{padding:9px 12px;border-bottom:1px solid var(--bdr);font-size:13px;vertical-align:middle;}
tr:last-child td{border-bottom:none;}
tr:hover td{background:rgba(255,255,255,.02);}
.pill{display:inline-block;padding:3px 9px;border-radius:4px;font-size:11px;font-weight:700;}
.g-aplus{background:rgba(74,240,200,.15);color:var(--acc);border:1px solid rgba(74,240,200,.3);}
.g-a{background:rgba(59,130,246,.15);color:var(--acc2);border:1px solid rgba(59,130,246,.3);}
.g-b{background:rgba(245,158,11,.12);color:var(--warn);border:1px solid rgba(245,158,11,.3);}
.g-c{background:rgba(100,100,120,.12);color:var(--mut);border:1px solid var(--bdr);}
.s-open{background:rgba(59,130,246,.12);color:var(--acc2);border:1px solid rgba(59,130,246,.25);}
.s-win{background:rgba(52,211,153,.12);color:var(--pos);border:1px solid rgba(52,211,153,.25);}
.s-loss{background:rgba(244,63,94,.12);color:var(--neg);border:1px solid rgba(244,63,94,.25);}
.s-expired{background:rgba(100,100,120,.1);color:var(--mut);border:1px solid var(--bdr);}
.badge{display:inline-flex;align-items:center;gap:4px;padding:4px 10px;border-radius:4px;font-size:11px;font-weight:700;}
.badge-win{background:rgba(52,211,153,.15);color:var(--pos);}
.badge-loss{background:rgba(244,63,94,.15);color:var(--neg);}
.badge-open{background:rgba(59,130,246,.12);color:var(--acc2);}
.badge-expired{background:rgba(100,100,120,.1);color:var(--mut);}
.disclaimer{background:rgba(245,158,11,.06);border:1px solid rgba(245,158,11,.25);border-radius:8px;
  padding:14px 18px;margin-top:24px;font-size:12px;color:var(--warn);line-height:1.6;}
.empty-state{text-align:center;padding:60px 20px;color:var(--mut);}
.empty-state .icon{font-size:48px;margin-bottom:16px;}
.empty-state p{font-size:15px;margin-bottom:8px;color:var(--txt);}
.empty-state small{font-size:12px;}
#chart-canvas{width:100%;height:200px;}
.proof-row td:first-child{font-family:var(--mono);font-size:11px;color:var(--mut);}
.expand-btn{background:none;border:none;color:var(--mut);cursor:pointer;font-size:11px;padding:2px 6px;
  border-radius:3px;}
.expand-btn:hover{color:var(--acc);background:rgba(74,240,200,.06);}
.expand-content{display:none;padding:10px 12px;background:var(--sur2);border-radius:6px;margin-top:6px;
  font-size:12px;line-height:1.7;color:var(--txt);}
.expand-content.open{display:block;}
.reason-label{color:var(--mut);font-size:11px;text-transform:uppercase;letter-spacing:.05em;}
</style>
"""

_HEAD = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} — ETHSignalBot</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Syne:wght@400;700;800&family=JetBrains+Mono:wght@400;600&display=swap" rel="stylesheet">
""" + _CSS + """
</head>
<body>
<div class="wrap">
"""

_NAV = """
<header>
  <div class="logo">
    <div class="logo-mark">⚡</div>
    <div class="logo-text">ETH<span>Signal</span>Bot</div>
  </div>
  <nav>
    <a href="/" class="nav-lnk">📊 Dashboard</a>
    <a href="/public" class="nav-lnk {pub_active}">📈 Performance</a>
    <a href="/proof" class="nav-lnk {proof_active}">🔍 Proof</a>
    <a href="/trades" class="nav-lnk">📋 Trades</a>
    <a href="/logs" class="nav-lnk">🗒 Logs</a>
  </nav>
</header>
"""


def _grade_pill(grade: str) -> str:
    cls = {"A+": "g-aplus", "A": "g-a", "B": "g-b"}.get(grade, "g-c")
    return f'<span class="pill {cls}">{grade}</span>'


def _status_pill(status: str) -> str:
    cls = {"open": "s-open", "win": "s-win", "loss": "s-loss", "expired": "s-expired"}.get(status, "s-open")
    return f'<span class="pill {cls}">{status.upper()}</span>'


def _badge(status: str) -> str:
    cls = {"win": "badge-win", "loss": "badge-loss", "open": "badge-open", "expired": "badge-expired"}.get(status, "badge-open")
    icon = {"win": "✅", "loss": "❌", "open": "🔵", "expired": "⏰"}.get(status, "⚪")
    return f'<span class="badge {cls}">{icon} {status.upper()}</span>'


def _fmt_pnl(pnl: Any) -> str:
    if pnl is None:
        return '<span style="color:var(--mut)">—</span>'
    v = float(pnl)
    cls = "pos" if v >= 0 else "neg"
    sign = "+" if v >= 0 else ""
    return f'<span class="{cls}">{sign}${v:.2f}</span>'


def _fmt_pnl_pct(p: Any) -> str:
    if p is None:
        return '<span style="color:var(--mut)">—</span>'
    v = float(p)
    cls = "pos" if v >= 0 else "neg"
    sign = "+" if v >= 0 else ""
    return f'<span class="{cls}">{sign}{v:.1f}%</span>'


def _fmt_ts(ts: Any) -> str:
    if not ts:
        return "—"
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(ts)[:16]


def _fmt_price(p: Any) -> str:
    if p is None:
        return "—"
    return f"${float(p):,.2f}"


# ── Public performance dashboard ──────────────────────────────────────────

def _build_public_page(stats: dict, signals: List[dict]) -> str:
    win_rate = stats.get("win_rate", 0.0)
    total_pnl = stats.get("total_pnl", 0.0)
    avg_roi = stats.get("avg_roi_pct", 0.0)
    max_dd = stats.get("max_drawdown", 0.0)
    total_sig = stats.get("total_signals", 0)
    best_grade = stats.get("best_grade", "—")
    wins = stats.get("wins", 0)
    losses = stats.get("losses", 0)
    equity = stats.get("equity_curve", [])

    pnl_cls = "pos" if total_pnl >= 0 else "neg"
    pnl_sign = "+" if total_pnl >= 0 else ""
    roi_cls = "pos" if avg_roi >= 0 else "neg"
    roi_sign = "+" if avg_roi >= 0 else ""

    # Stat cards
    stats_html = f"""
<div class="grid grid-4" style="margin-bottom:16px;">
  <div class="stat-card">
    <div class="stat-label">Total Signals</div>
    <div class="stat-value acc">{total_sig}</div>
    <div class="stat-sub">{wins}W / {losses}L closed</div>
  </div>
  <div class="stat-card">
    <div class="stat-label">Win Rate</div>
    <div class="stat-value {'pos' if win_rate >= 50 else 'warn'}">{win_rate:.1f}%</div>
    <div class="stat-sub">Of closed signals</div>
  </div>
  <div class="stat-card">
    <div class="stat-label">Total P&L</div>
    <div class="stat-value {pnl_cls}">{pnl_sign}${total_pnl:.2f}</div>
    <div class="stat-sub">Paper trading</div>
  </div>
  <div class="stat-card">
    <div class="stat-label">Avg ROI %</div>
    <div class="stat-value {roi_cls}">{roi_sign}{avg_roi:.1f}%</div>
    <div class="stat-sub">Per closed trade</div>
  </div>
</div>
<div class="grid grid-4" style="margin-bottom:20px;">
  <div class="stat-card">
    <div class="stat-label">Best Grade</div>
    <div class="stat-value acc">{best_grade}</div>
    <div class="stat-sub">Highest conviction</div>
  </div>
  <div class="stat-card">
    <div class="stat-label">Max Drawdown</div>
    <div class="stat-value neg">-${max_dd:.2f}</div>
    <div class="stat-sub">Peak-to-trough</div>
  </div>
  <div class="stat-card">
    <div class="stat-label">Open Signals</div>
    <div class="stat-value acc">{stats.get('total_signals',0) - stats.get('total_closed',0)}</div>
    <div class="stat-sub">Active positions</div>
  </div>
  <div class="stat-card">
    <div class="stat-label">Closed</div>
    <div class="stat-value">{stats.get('total_closed',0)}</div>
    <div class="stat-sub">Completed trades</div>
  </div>
</div>
"""

    # Equity curve chart
    chart_html = ""
    if equity:
        labels = [e.get("t", "")[:10] for e in equity]
        values = [e.get("v", 0) for e in equity]
        labels_json = json.dumps(labels)
        values_json = json.dumps(values)
        chart_html = f"""
<div class="section">
  <div class="section-title">Equity Curve</div>
  <canvas id="chart-canvas"></canvas>
</div>
<script>
(function(){{
  var canvas = document.getElementById('chart-canvas');
  if(!canvas)return;
  var ctx = canvas.getContext('2d');
  var labels = {labels_json};
  var values = {values_json};
  if(!values.length)return;
  var W=canvas.clientWidth||800, H=200;
  canvas.width=W; canvas.height=H;
  var pad={{t:20,r:20,b:40,l:60}};
  var dw=W-pad.l-pad.r, dh=H-pad.t-pad.b;
  var mn=Math.min(...values), mx=Math.max(...values);
  if(mn===mx){{mn=mn-1;mx=mx+1;}}
  var n=values.length;
  function cx(i){{return pad.l + (i/(n-1||1))*dw;}}
  function cy(v){{return pad.t + (1-(v-mn)/(mx-mn))*dh;}}
  // grid lines
  ctx.strokeStyle='#1e2535';ctx.lineWidth=1;
  for(var g=0;g<=4;g++){{
    var gy=pad.t+g/4*dh;
    ctx.beginPath();ctx.moveTo(pad.l,gy);ctx.lineTo(pad.l+dw,gy);ctx.stroke();
    var lv=mx-(mx-mn)*g/4;
    ctx.fillStyle='#5b6888';ctx.font='11px monospace';ctx.textAlign='right';
    ctx.fillText((lv>=0?'+':'')+lv.toFixed(0),pad.l-6,gy+4);
  }}
  // zero line
  if(mn<0&&mx>0){{
    var zy=cy(0);
    ctx.strokeStyle='#2a3349';ctx.lineWidth=1.5;
    ctx.setLineDash([4,4]);
    ctx.beginPath();ctx.moveTo(pad.l,zy);ctx.lineTo(pad.l+dw,zy);ctx.stroke();
    ctx.setLineDash([]);
  }}
  // fill area
  var grad=ctx.createLinearGradient(0,pad.t,0,pad.t+dh);
  grad.addColorStop(0,'rgba(74,240,200,0.18)');
  grad.addColorStop(1,'rgba(74,240,200,0.01)');
  ctx.beginPath();
  ctx.moveTo(cx(0),cy(values[0]));
  for(var i=1;i<n;i++)ctx.lineTo(cx(i),cy(values[i]));
  ctx.lineTo(cx(n-1),H-pad.b);ctx.lineTo(cx(0),H-pad.b);ctx.closePath();
  ctx.fillStyle=grad;ctx.fill();
  // line
  ctx.beginPath();ctx.strokeStyle='#4af0c8';ctx.lineWidth=2;ctx.lineJoin='round';
  for(var i=0;i<n;i++){{
    if(i===0)ctx.moveTo(cx(0),cy(values[0]));
    else ctx.lineTo(cx(i),cy(values[i]));
  }}
  ctx.stroke();
  // x-axis labels (max 6)
  ctx.fillStyle='#5b6888';ctx.font='10px monospace';ctx.textAlign='center';
  var step=Math.max(1,Math.floor(n/6));
  for(var i=0;i<n;i+=step){{
    ctx.fillText(labels[i]||'',cx(i),H-pad.b+16);
  }}
}})();
</script>
"""
    else:
        chart_html = """
<div class="section">
  <div class="section-title">Equity Curve</div>
  <div class="empty-state" style="padding:40px;">
    <div class="icon">📈</div>
    <p>No closed trades yet</p>
    <small>Equity curve will appear after the first signal closes</small>
  </div>
</div>
"""

    # Last 50 signals table
    if signals:
        rows = ""
        for s in signals[:50]:
            rows += f"""
<tr>
  <td class="proof-row">{_fmt_ts(s.get('timestamp'))}</td>
  <td>{s.get('asset','ETH')}</td>
  <td><b>{s.get('direction','—')}</b></td>
  <td>{_fmt_price(s.get('entry_price'))}</td>
  <td>{_fmt_price(s.get('target_price'))}</td>
  <td>{_fmt_price(s.get('stop_loss'))}</td>
  <td>{s.get('confidence','—')}%</td>
  <td>{_grade_pill(s.get('grade','—'))}</td>
  <td>{_status_pill(s.get('status','open'))}</td>
  <td>{_fmt_pnl(s.get('pnl'))}</td>
</tr>"""
        signals_html = f"""
<div class="section">
  <div class="section-title">Last 50 Signals</div>
  <div style="overflow-x:auto;">
  <table>
    <thead><tr>
      <th>Time (UTC)</th><th>Asset</th><th>Direction</th>
      <th>Entry</th><th>Target</th><th>Stop</th>
      <th>Confidence</th><th>Grade</th><th>Status</th><th>P&L</th>
    </tr></thead>
    <tbody>{rows}</tbody>
  </table>
  </div>
</div>"""
    else:
        signals_html = """
<div class="section">
  <div class="section-title">Last 50 Signals</div>
  <div class="empty-state">
    <div class="icon">🔍</div>
    <p>No signals recorded yet</p>
    <small>Signals will appear here as the bot generates them</small>
  </div>
</div>"""

    disclaimer = """
<div class="disclaimer">
  ⚠️ <strong>Disclaimer:</strong> All signals shown are for <strong>research and educational purposes only</strong>.
  This is not financial advice. Past performance does not guarantee future results.
  Cryptocurrency trading involves substantial risk of loss. Never invest more than you can afford to lose.
</div>"""

    body = f"""
{_HEAD.replace('{title}', 'Public Performance')}
{_NAV.replace('{pub_active}', 'active').replace('{proof_active}', '')}
<div class="page-title">📈 <span>Live</span> Performance Dashboard</div>
<p class="page-sub">Real-time signal performance — all results, winners and losers.</p>
{stats_html}
{chart_html}
{signals_html}
{disclaimer}
</div></body></html>"""
    return body


# ── Public proof page ─────────────────────────────────────────────────────

def _build_proof_page(closed: List[dict]) -> str:
    if closed:
        rows = ""
        for i, s in enumerate(closed):
            sid = s.get("signal_id", f"sig-{i}")
            reason = s.get("reason", "")
            vol_r = s.get("volatility_reason", "")
            reg_r = s.get("regime_reason", "")
            risk_w = s.get("risk_warning", "")
            has_detail = any([reason, vol_r, reg_r, risk_w])

            detail_html = ""
            if has_detail:
                detail_html = f"""
<button class="expand-btn" onclick="toggleDetail('{sid}')">▾ Details</button>
<div class="expand-content" id="detail-{sid}">
  {'<p><span class="reason-label">Edge</span><br>' + reason + '</p>' if reason else ''}
  {'<p style="margin-top:8px;"><span class="reason-label">Volatility</span><br>' + vol_r + '</p>' if vol_r else ''}
  {'<p style="margin-top:8px;"><span class="reason-label">Regime</span><br>' + reg_r + '</p>' if reg_r else ''}
  {'<p style="margin-top:8px;"><span class="reason-label">Risk</span><br>' + risk_w + '</p>' if risk_w else ''}
</div>"""

            rows += f"""
<tr>
  <td style="font-family:var(--mono);font-size:11px;color:var(--mut);">{_fmt_ts(s.get('timestamp'))}</td>
  <td>{s.get('asset','ETH')}</td>
  <td><b>{s.get('direction','—')}</b></td>
  <td>{_fmt_price(s.get('entry_price'))}</td>
  <td>{_fmt_price(s.get('target_price'))}</td>
  <td>{_fmt_price(s.get('stop_loss'))}</td>
  <td>{_grade_pill(s.get('grade','—'))}</td>
  <td>{_badge(s.get('status','open'))}</td>
  <td>{_fmt_pnl(s.get('pnl'))}</td>
  <td>{_fmt_pnl_pct(s.get('pnl_pct'))}</td>
  <td>{detail_html}</td>
</tr>"""

        total = len(closed)
        wins = sum(1 for s in closed if s.get("status") == "win")
        losses = sum(1 for s in closed if s.get("status") == "loss")
        expired = sum(1 for s in closed if s.get("status") == "expired")

        summary_html = f"""
<div class="grid grid-4" style="margin-bottom:20px;">
  <div class="stat-card"><div class="stat-label">Total Closed</div><div class="stat-value acc">{total}</div></div>
  <div class="stat-card"><div class="stat-label">Wins</div><div class="stat-value pos">{wins}</div></div>
  <div class="stat-card"><div class="stat-label">Losses</div><div class="stat-value neg">{losses}</div></div>
  <div class="stat-card"><div class="stat-label">Expired</div><div class="stat-value warn">{expired}</div></div>
</div>"""

        proof_html = f"""
{summary_html}
<div class="section">
  <div class="section-title">All Closed Signals — Nothing Hidden</div>
  <div style="overflow-x:auto;">
  <table>
    <thead><tr>
      <th>Time (UTC)</th><th>Asset</th><th>Direction</th>
      <th>Entry</th><th>Target</th><th>Stop</th>
      <th>Grade</th><th>Result</th><th>P&L $</th><th>P&L %</th><th>Explanation</th>
    </tr></thead>
    <tbody>{rows}</tbody>
  </table>
  </div>
</div>"""
    else:
        proof_html = """
<div class="section">
  <div class="section-title">All Closed Signals</div>
  <div class="empty-state">
    <div class="icon">🔍</div>
    <p>No closed signals yet</p>
    <small>Proof of every signal — wins AND losses — will appear here once trades close.
    <br>We don't cherry-pick results.</small>
  </div>
</div>"""

    disclaimer = """
<div class="disclaimer">
  ⚠️ <strong>Disclaimer:</strong> This page shows <strong>every closed signal</strong>, including losses and expired trades.
  We do not hide failed signals. All results are for <strong>research and educational purposes only</strong>.
  This is not financial advice. Cryptocurrency trading involves substantial risk of loss.
</div>"""

    expand_js = """
<script>
function toggleDetail(id){
  var el=document.getElementById('detail-'+id);
  if(el){el.classList.toggle('open');}
}
</script>"""

    body = f"""
{_HEAD.replace('{title}', 'Signal Proof Ledger')}
{_NAV.replace('{pub_active}', '').replace('{proof_active}', 'active')}
<div class="page-title">🔍 Signal <span>Proof</span> Ledger</div>
<p class="page-sub">Every closed signal with original prediction and result. No cherry-picking. Losers included.</p>
{proof_html}
{disclaimer}
{expand_js}
</div></body></html>"""
    return body


# ── Route registration ────────────────────────────────────────────────────

def register_public_routes(app: Flask) -> None:
    """Register /public and /proof routes. Call from create_app()."""

    def _get_ledger():
        """Import ledger lazily to avoid circular imports at module load time."""
        try:
            from app.tracking.signal_ledger import get_ledger
            return get_ledger()
        except Exception as e:
            log.warning("Ledger unavailable", error=str(e))
            return None

    @app.route("/public")
    def public_dashboard() -> Response:
        try:
            ledger = _get_ledger()
            stats = ledger.get_stats() if ledger else {}
            signals = ledger.get_recent(50) if ledger else []
        except Exception as e:
            log.error("public_dashboard error", error=str(e))
            stats, signals = {}, []
        return Response(_build_public_page(stats, signals), mimetype="text/html")

    @app.route("/proof")
    def proof_page() -> Response:
        try:
            ledger = _get_ledger()
            closed = ledger.get_closed() if ledger else []
        except Exception as e:
            log.error("proof_page error", error=str(e))
            closed = []
        return Response(_build_proof_page(closed), mimetype="text/html")

    @app.route("/api/public/stats")
    def api_public_stats() -> Response:
        try:
            ledger = _get_ledger()
            stats = ledger.get_stats() if ledger else {}
        except Exception as e:
            log.error("api_public_stats error", error=str(e))
            stats = {"error": str(e)}
        return jsonify(stats)

    @app.route("/api/public/signals")
    def api_public_signals() -> Response:
        try:
            ledger = _get_ledger()
            signals = ledger.get_recent(50) if ledger else []
        except Exception as e:
            log.error("api_public_signals error", error=str(e))
            signals = []
        return jsonify(signals)

    log.info("Public routes registered: /public /proof /api/public/stats /api/public/signals")
