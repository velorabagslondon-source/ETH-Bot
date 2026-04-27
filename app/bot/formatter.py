"""
app/bot/formatter.py

Telegram message formatter.

Produces clean, concise Telegram messages for:
  - New signal alerts
  - /status command
  - /performance command
  - Block/error notifications
"""
from __future__ import annotations

from typing import List, Optional

from app.engine.stage10_signal_gate import SignalOutput
from app.tracking.performance_tracker import PerformanceSummary
from app.utils.time_utils import format_datetime_utc, format_dte


# Grade → emoji map
GRADE_EMOJI = {"A+": "🟢", "A": "🔵", "B": "🟡", "FAIL": "🔴"}
DIRECTION_EMOJI = {"BULLISH": "📈", "BEARISH": "📉", "NEUTRAL": "➡️"}
STRATEGY_LABELS = {
    "long_call": "Long Call",
    "long_put": "Long Put",
    "bull_call_spread": "Bull Call Spread",
    "bear_put_spread": "Bear Put Spread",
    "long_straddle": "Long Straddle",
    "long_strangle": "Long Strangle",
    "iron_condor": "Iron Condor",
    "short_strangle": "Short Strangle",
}


def format_signal(signal: SignalOutput) -> str:
    """Format a new signal as a Telegram message."""
    grade_emoji = GRADE_EMOJI.get(signal.grade, "⚪")
    dir_emoji = DIRECTION_EMOJI.get(signal.bias, "➡️")
    strategy_label = STRATEGY_LABELS.get(signal.strategy, signal.strategy)
    dte_str = format_dte(signal.dte)
    option_label = "CALL 📞" if signal.option_type == "call" else "PUT 📋"

    iv_str = f"{signal.mark_iv:.1f}%" if signal.mark_iv else "N/A"
    rv_str = f"{(signal.realized_vol or 0) * 100:.1f}%" if signal.realized_vol else "N/A"
    ivrv_str = f"{signal.iv_rv_ratio:.2f}"
    skew_str = f"{signal.put_call_skew:+.1f}"
    rr_str = f"{signal.risk_reward:.1f}:1"

    lines = [
        f"{grade_emoji} *ETH OPTIONS SIGNAL* — Grade {signal.grade}",
        f"━━━━━━━━━━━━━━━━━━━━━━",
        f"📌 `{signal.instrument_name}`",
        f"Type: {option_label}  |  Strike: ${signal.strike:,.0f}",
        f"Expiry: {signal.expiry_str}  |  DTE: {dte_str}",
        f"",
        f"🎯 *Strategy:* {strategy_label}",
        f"Bias: {dir_emoji} {signal.bias}  |  Regime: `{signal.regime}`",
        f"",
        f"💰 *Entry*",
        f"Entry Price: `{signal.adjusted_entry_price:.4f} ETH`",
        f"Unit Size: ~${signal.unit_size_usd:.0f}",
        f"ETH Spot: ${signal.eth_spot:,.0f}",
        f"",
        f"🎯 *Exits*",
        f"Target 1 (50%): `{signal.target_1_price:.4f}` (+{(signal.target_1_price/signal.entry_price - 1)*100:.0f}%)",
        f"Target 2 (full): `{signal.target_2_price:.4f}` (+{(signal.target_2_price/signal.entry_price - 1)*100:.0f}%)",
        f"Stop Loss: `{signal.stop_loss_price:.4f}` (-{(1 - signal.stop_loss_price/signal.entry_price)*100:.0f}%)",
        f"R/R: {rr_str}",
        f"",
        f"📊 *Volatility*",
        f"IV: {iv_str}  |  RV: {rv_str}  |  IV/RV: {ivrv_str}",
        f"DVOL Rank (30d): {signal.dvol_rank_30d:.0f}%  |  Skew: {skew_str}",
        f"",
        f"📋 *Score:* {signal.score:.1f}/100",
        f"Time Stop: {format_datetime_utc(signal.time_stop_dt)}",
        f"Invalidation: ETH ${signal.invalidation_spot_price:,.0f}",
        f"",
        f"🆔 `{signal.signal_id}`",
        f"⏰ {format_datetime_utc(signal.generated_at)}",
    ]

    if signal.valid_until:
        lines.append(f"⌛ Valid until: {format_datetime_utc(signal.valid_until)}")

    return "\n".join(lines)


def format_status(
    open_trades: int,
    open_calls: int,
    open_puts: int,
    daily_signals: int,
    daily_premium: float,
    loss_streak: int,
    stress_blocked: bool,
    stress_reason: Optional[str],
    eth_spot: float,
    dvol_rank: float,
    paper_mode: bool,
) -> str:
    """Format /status response."""
    mode = "📄 PAPER MODE" if paper_mode else "🔴 LIVE MODE"
    block_str = f"🚫 BLOCKED: {stress_reason}" if stress_blocked else "✅ Clear"

    lines = [
        f"📡 *Bot Status*  {mode}",
        f"━━━━━━━━━━━━━━━━━━━━━━",
        f"ETH Spot: ${eth_spot:,.0f}  |  DVOL Rank: {dvol_rank:.0f}%",
        f"",
        f"📂 *Portfolio*",
        f"Open Trades: {open_trades}  (Calls: {open_calls} | Puts: {open_puts})",
        f"Daily Premium Spent: ${daily_premium:.0f}",
        f"Daily Signals Sent: {daily_signals}",
        f"Loss Streak: {loss_streak}",
        f"",
        f"🛑 *Block Status:* {block_str}",
    ]
    return "\n".join(lines)


def format_performance(summary: PerformanceSummary) -> str:
    """Format /performance response."""
    win_rate_pct = summary.win_rate * 100
    accuracy_pct = summary.score_accuracy * 100

    grade_lines = []
    for grade in ["A+", "A", "B"]:
        g = summary.by_grade.get(grade, {})
        if g.get("count", 0) > 0:
            grade_lines.append(
                f"  {grade}: {g['count']} trades, {g['win_rate']*100:.0f}% WR, ${g['total_pnl']:.0f} PnL"
            )

    lines = [
        f"📊 *Performance* — {summary.window_label}",
        f"━━━━━━━━━━━━━━━━━━━━━━",
        f"Trades: {summary.total_trades}  (W:{summary.wins} L:{summary.losses} BE:{summary.breakevens})",
        f"Win Rate: {win_rate_pct:.1f}%",
        f"",
        f"💵 *PnL*",
        f"Total: ${summary.total_pnl_usd:.2f}",
        f"Avg Win: ${summary.avg_win_usd:.2f}  |  Avg Loss: ${summary.avg_loss_usd:.2f}",
        f"Best: ${summary.best_trade_usd:.2f}  |  Worst: ${summary.worst_trade_usd:.2f}",
        f"Expectancy: ${summary.expectancy_usd:.2f}/trade",
        f"",
        f"📈 *Metrics*",
        f"Profit Factor: {summary.profit_factor:.2f}",
        f"Max Drawdown: ${summary.max_drawdown_usd:.2f}",
        f"Avg Hold: {summary.avg_hold_hours:.1f}h",
        f"Score Accuracy (A/A+): {accuracy_pct:.0f}%",
    ]

    if grade_lines:
        lines += ["", "🎯 *By Grade*"] + grade_lines

    return "\n".join(lines)


def format_event_block(reason: str) -> str:
    return f"⚠️ *Event Risk Block*\nPipeline blocked: {reason}"


def format_error(context: str, error: str) -> str:
    return f"❌ *Error in {context}*\n`{error[:200]}`"


# ── Upgraded signal format (v8 public proof edition) ──────────────────────

def format_signal_v8(
    signal: "SignalOutput",
    dashboard_port: int = 8080,
    explanation: Optional[dict] = None,
) -> str:
    """
    New Telegram format with:
      - Grade badge headline
      - Direction / Entry / Target / Stop
      - Confidence %
      - Why block (regime, volatility, risk)
      - Proof link

    Works as a drop-in alongside format_signal(); callers choose which to use.
    """
    grade = signal.grade
    grade_emoji = GRADE_EMOJI.get(grade, "⚪")

    # Direction (bias → long/short label)
    direction = "LONG 📈" if signal.bias == "BULLISH" else ("SHORT 📉" if signal.bias == "BEARISH" else "NEUTRAL ➡️")

    confidence = round(getattr(signal, "score", 0))

    entry = getattr(signal, "adjusted_entry_price", None) or signal.entry_price
    target = signal.target_1_price
    stop = signal.stop_loss_price
    eth_spot = getattr(signal, "eth_spot", 0) or 0

    # Build Why block from explanation if provided, else fallback
    if explanation:
        regime_line = explanation.get("regime_reason", "")[:120]
        vol_line = explanation.get("volatility_reason", "")[:120]
        risk_line = explanation.get("risk_warning", "")[:120]
    else:
        regime = getattr(signal, "regime", "Unknown") or "Unknown"
        vol_regime = getattr(signal, "vol_regime", "") or ""
        regime_line = f"Regime: {regime}"
        vol_line = f"Vol regime: {vol_regime}" if vol_regime else f"DVOL rank: {getattr(signal, 'dvol_rank_30d', 0):.0f}%"
        risk_line = f"Stop is {abs((entry - stop) / entry * 100):.1f}% from entry. Honour your stop."

    lines = [
        f"{grade_emoji} *ETH SIGNAL — Grade {grade}*",
        f"━━━━━━━━━━━━━━━━━━━━━━",
        f"Direction: *{direction}*",
        f"Entry:  `${entry:.4f}`  (ETH ${eth_spot:,.0f})",
        f"Target: `${target:.4f}`",
        f"Stop:   `${stop:.4f}`",
        f"Confidence: *{confidence}%*",
        f"",
        f"*Why:*",
        f"• Market regime: {regime_line}",
        f"• Volatility: {vol_line}",
        f"• Risk: {risk_line}",
        f"",
        f"Status & proof:",
        f"http://localhost:{dashboard_port}/proof",
        f"",
        f"🆔 `{signal.signal_id}`",
        f"_For research and education only. Not financial advice._",
    ]
    return "\n".join(lines)
