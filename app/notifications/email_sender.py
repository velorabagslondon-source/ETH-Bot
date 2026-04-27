"""
app/notifications/email_sender.py

Email notification dispatcher for ETH Signal Bot.

Supports:
  - Signal alerts (A+ / A grade signals)
  - Daily performance report
  - Error alerts
  - Custom messages

Configuration via environment variables:
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SMTP_FROM, EMAIL_TO
"""
from __future__ import annotations

import os
import smtplib
import traceback
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Optional

from app.logger import get_logger

log = get_logger("email_sender")
UTC = timezone.utc


def _get_smtp_config() -> dict:
    return {
        "host":    os.environ.get("SMTP_HOST", "smtp.gmail.com"),
        "port":    int(os.environ.get("SMTP_PORT", "587")),
        "user":    os.environ.get("SMTP_USER", ""),
        "passwd":  os.environ.get("SMTP_PASS", ""),
        "from":    os.environ.get("SMTP_FROM", os.environ.get("SMTP_USER", "")),
        "to":      os.environ.get("EMAIL_TO", ""),
        "enabled": os.environ.get("EMAIL_NOTIFICATIONS", "false").lower() in ("1", "true", "yes"),
    }


def is_email_configured() -> bool:
    cfg = _get_smtp_config()
    return bool(cfg["enabled"] and cfg["user"] and cfg["passwd"] and cfg["to"])


def _send_raw(subject: str, html_body: str, plain_body: str = "") -> bool:
    """Low-level send via SMTP. Returns True on success."""
    cfg = _get_smtp_config()

    if not is_email_configured():
        log.debug("Email not configured — skipping", subject=subject)
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = cfg["from"]
    msg["To"]      = cfg["to"]

    if plain_body:
        msg.attach(MIMEText(plain_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    try:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=10) as smtp:
            smtp.ehlo()
            smtp.starttls()
            smtp.login(cfg["user"], cfg["passwd"])
            smtp.sendmail(cfg["from"], cfg["to"].split(","), msg.as_string())
        log.info("Email sent", subject=subject, to=cfg["to"])
        return True
    except Exception as exc:
        log.error("Email send failed", subject=subject, error=str(exc))
        return False


# ── Email Templates ────────────────────────────────────────────────────────

_BASE_STYLE = """
<style>
  body { font-family: 'Segoe UI', Arial, sans-serif; background: #060810; color: #dde3f0; margin: 0; padding: 0; }
  .wrap { max-width: 600px; margin: 0 auto; padding: 28px 20px; }
  .header { background: linear-gradient(135deg, #0d1117, #161b27); border: 1px solid #1e2535;
             border-radius: 10px; padding: 20px 24px; margin-bottom: 20px; }
  .logo { font-size: 20px; font-weight: 800; color: #4af0c8; letter-spacing: -0.02em; }
  .logo span { color: #dde3f0; }
  .card { background: #0d1117; border: 1px solid #1e2535; border-radius: 8px; padding: 18px 20px; margin-bottom: 14px; }
  .card-title { font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em; color: #5b6888; margin-bottom: 8px; }
  .card-val { font-size: 24px; font-weight: 700; font-family: 'Courier New', monospace; color: #4af0c8; }
  .pill { display: inline-block; padding: 3px 10px; border-radius: 4px; font-size: 12px; font-weight: 700; }
  .aplus { background: rgba(74,240,200,.15); color: #4af0c8; border: 1px solid rgba(74,240,200,.3); }
  .a     { background: rgba(59,130,246,.15); color: #3b82f6; border: 1px solid rgba(59,130,246,.3); }
  .b     { background: rgba(245,158,11,.15); color: #f59e0b; border: 1px solid rgba(245,158,11,.3); }
  .pos   { color: #34d399; } .neg { color: #f43f5e; }
  .row   { display: flex; justify-content: space-between; padding: 6px 0; border-bottom: 1px solid #1e2535; font-size: 13px; }
  .row:last-child { border-bottom: none; }
  .label { color: #5b6888; }
  .footer { text-align: center; font-size: 11px; color: #5b6888; margin-top: 24px; }
  code { background: #161b27; padding: 2px 6px; border-radius: 4px; font-family: 'Courier New', monospace; font-size: 12px; color: #4af0c8; }
</style>
"""


def send_signal_alert(signal_data: dict) -> bool:
    """Send email alert for a new A+/A grade signal."""
    grade    = signal_data.get("grade", "?")
    score    = signal_data.get("score", 0)
    inst     = signal_data.get("instrument_name", "?")
    strategy = signal_data.get("strategy", "?").replace("_", " ").title()
    sig_id   = signal_data.get("signal_id", "")
    ts       = str(signal_data.get("generated_at", datetime.now(UTC).isoformat()))[:19]

    g_cls = {"A+": "aplus", "A": "a", "B": "b"}.get(grade, "b")
    subject = f"🔔 ETH Signal Bot — {grade} Grade Signal: {inst}"

    html = f"""<!DOCTYPE html><html><head>{_BASE_STYLE}</head><body><div class="wrap">
      <div class="header">
        <div class="logo">ETH<span>Signal</span>Bot</div>
        <div style="font-size:12px;color:#5b6888;margin-top:4px;">New signal detected</div>
      </div>
      <div class="card">
        <div class="card-title">Signal Grade</div>
        <div class="card-val"><span class="pill {g_cls}">{grade}</span> &nbsp; Score: {score:.1f}</div>
      </div>
      <div class="card">
        <div class="row"><span class="label">Instrument</span><code>{inst}</code></div>
        <div class="row"><span class="label">Strategy</span><span>{strategy}</span></div>
        <div class="row"><span class="label">Signal ID</span><code>{sig_id[:16]}</code></div>
        <div class="row"><span class="label">Generated At</span><span>{ts} UTC</span></div>
      </div>
      <div class="footer">ETH Signal Bot — Paper Trading Mode &nbsp;|&nbsp; <a href="http://localhost:5001" style="color:#4af0c8;">Open Dashboard</a></div>
    </div></body></html>"""

    plain = f"ETH Signal Bot\n{grade} Signal | Score {score:.1f}\nInstrument: {inst}\nStrategy: {strategy}\nID: {sig_id}\nAt: {ts} UTC"
    return _send_raw(subject, html, plain)


def send_daily_report(perf: dict, portfolio: dict, eth_spot: float) -> bool:
    """Send the automated daily performance report email."""
    today    = datetime.now(UTC).strftime("%Y-%m-%d")
    win_rate = perf.get("win_rate", 0) * 100
    total_pnl = perf.get("total_pnl_usd", 0.0)
    trades   = perf.get("total_trades", 0)
    wins     = perf.get("wins", 0)
    losses   = perf.get("losses", 0)
    pf       = perf.get("profit_factor", 0.0)
    exp      = perf.get("expectancy_usd", 0.0)
    open_t   = portfolio.get("open_trades", 0)
    daily_p  = portfolio.get("daily_premium", 0.0)

    pnl_cls = "pos" if total_pnl >= 0 else "neg"
    wr_cls  = "pos" if win_rate >= 50 else "neg"
    pnl_sgn = "+" if total_pnl >= 0 else ""

    subject = f"📊 ETH Signal Bot — Daily Report {today}"

    html = f"""<!DOCTYPE html><html><head>{_BASE_STYLE}</head><body><div class="wrap">
      <div class="header">
        <div class="logo">ETH<span>Signal</span>Bot</div>
        <div style="font-size:12px;color:#5b6888;margin-top:4px;">Daily Performance Report — {today}</div>
      </div>
      <div class="card">
        <div class="card-title">Total PnL (All-Time)</div>
        <div class="card-val {pnl_cls}">{pnl_sgn}${total_pnl:,.2f}</div>
      </div>
      <div class="card">
        <div class="row"><span class="label">ETH Spot</span><span><b>${eth_spot:,.0f}</b></span></div>
        <div class="row"><span class="label">Win Rate</span><span class="{wr_cls}"><b>{win_rate:.1f}%</b></span></div>
        <div class="row"><span class="label">Total Trades</span><span>{trades} ({wins}W / {losses}L)</span></div>
        <div class="row"><span class="label">Profit Factor</span><span>{'<span class="pos">' if pf >= 1.5 else ''}{pf:.2f}{'</span>' if pf >= 1.5 else ''}</span></div>
        <div class="row"><span class="label">Expectancy</span><span class="{'pos' if exp >= 0 else 'neg'}">${exp:+.2f} per trade</span></div>
        <div class="row"><span class="label">Open Trades</span><span>{open_t}</span></div>
        <div class="row"><span class="label">Daily Premium Spent</span><span>${daily_p:.0f}</span></div>
      </div>
      <div class="footer">ETH Signal Bot — Auto Daily Report &nbsp;|&nbsp; <a href="http://localhost:5001" style="color:#4af0c8;">Open Dashboard</a></div>
    </div></body></html>"""

    plain = (f"ETH Signal Bot — Daily Report {today}\n"
             f"PnL: {pnl_sgn}${total_pnl:,.2f} | Win Rate: {win_rate:.1f}%\n"
             f"Trades: {trades} ({wins}W / {losses}L) | PF: {pf:.2f}\n"
             f"ETH: ${eth_spot:,.0f} | Open: {open_t} | Premium: ${daily_p:.0f}")
    return _send_raw(subject, html, plain)


def send_error_alert(context: str, error_msg: str) -> bool:
    """Send email on critical errors."""
    ts      = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    subject = f"🚨 ETH Signal Bot — Error in {context}"
    html = f"""<!DOCTYPE html><html><head>{_BASE_STYLE}</head><body><div class="wrap">
      <div class="header">
        <div class="logo" style="color:#f43f5e;">ETH<span style="color:#dde3f0">Signal</span>Bot</div>
        <div style="font-size:12px;color:#5b6888;margin-top:4px;">Critical Error Alert</div>
      </div>
      <div class="card" style="border-color:#f43f5e30;">
        <div class="card-title">Context</div>
        <div style="font-size:15px;font-weight:600;color:#f43f5e;">{context}</div>
      </div>
      <div class="card">
        <div class="card-title">Error Message</div>
        <pre style="font-size:12px;color:#dde3f0;white-space:pre-wrap;word-break:break-all;">{error_msg}</pre>
      </div>
      <div class="row"><span class="label">Timestamp</span><span>{ts}</span></div>
      <div class="footer">ETH Signal Bot Auto-Alert</div>
    </div></body></html>"""
    return _send_raw(subject, html, f"ETH Signal Bot Error\nContext: {context}\nError: {error_msg}\nAt: {ts}")


def send_custom(subject: str, body_html: str, body_plain: str = "") -> bool:
    """Send a custom email."""
    return _send_raw(subject, body_html, body_plain)
