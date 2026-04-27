"""
app/bot/handlers_user.py

v5 Power Upgrade — Public User Telegram Handlers
=================================================

Commands (all users):
    /start        — welcome + full command list
    /status       — live portfolio + market state
    /performance  — win rate, PnL, expectancy (all-time)
    /signals      — last 5 signals with inline Details / Backtest / Watch buttons
    /risk         — risk exposure with progress bars + refresh button
    /regime       — multi-TF regime alignment with refresh button
    /rolling      — rolling 7d / 30d / all-time risk-adjusted stats
    /backtest     — run conservative preset backtest on recent signals
    /alerts       — last 10 fired alerts from alert manager
    /watchlist    — active watchlist items

Callback query handlers (inline keyboard buttons):
    sig_detail|<id>   — full expanded signal card
    sig_backtest|<id> — mini backtest filtered by that signal's grade+bias+regime
    sig_dismiss|<id>  — remove keyboard from message
    watch_add|<id>    — add signal instrument to watchlist
    risk_refresh      — re-run /risk in-place
    regime_refresh    — re-run /regime in-place
    alert_ack|<rule>  — acknowledge an alert
"""
from __future__ import annotations

from aiogram import Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.bot.formatter import format_performance, format_status
from app.bot.inline_keyboards import (
    alert_keyboard,
    regime_keyboard,
    risk_keyboard,
    signal_keyboard,
)
from app.config import get_config
from app.dashboard.app import _dashboard_state as _dash_state
from app.logger import get_logger

log = get_logger("user_handlers")

# Shared state — injected by orchestrator at startup
_app_state: dict = {}


def set_app_state(state: dict) -> None:
    global _app_state
    _app_state = state


# ── Visual helpers ─────────────────────────────────────────────────────────

_GRADE_EMOJI  = {"A+": "🟢", "A": "🔵", "B": "🟡", "FAIL": "🔴"}
_BIAS_EMOJI   = {"BULLISH": "📈", "BEARISH": "📉", "NEUTRAL": "➡️"}
_REGIME_EMOJI = {"EXTREME_VOL": "🔥", "HIGH_VOL": "⚡", "NORMAL": "🟢", "LOW_VOL": "💤"}
_MODE_EMOJI   = {"AGGRESSIVE": "🚀", "NORMAL": "🟢", "CONSERVATIVE": "🛡️", "PAUSE": "⏸️"}


def _bar(value: float, maximum: float, width: int = 10) -> str:
    if maximum <= 0:
        pct = 0.0
    else:
        pct = min(value / maximum, 1.0)
    filled = round(pct * width)
    return f"`{'█' * filled}{'░' * (width - filled)}` {pct * 100:.0f}%"


def _fmt_signal_line(s: dict) -> str:
    grade  = s.get("grade", "—")
    emoji  = _GRADE_EMOJI.get(grade, "⚪")
    inst   = s.get("instrument_name", "—")
    strat  = s.get("strategy", "—").replace("_", " ").title()
    score  = s.get("score", 0)
    status = s.get("status", "—")
    bias   = s.get("bias", "—")
    b_em   = _BIAS_EMOJI.get(bias, "")
    regime = s.get("regime", "")
    pnl    = s.get("pnl_usd")
    pnl_str = f"  PnL: ${pnl:+.0f}" if pnl is not None else ""
    ts     = str(s.get("generated_at", ""))[:16]
    return (
        f"{emoji} `{inst}`  Grade *{grade}*  Score {score:.0f}\n"
        f"   {strat} · {b_em}{bias} · {regime}\n"
        f"   Status: {status}{pnl_str} · {ts}"
    )


def _find_signal(sig_id: str) -> dict | None:
    for s in _app_state.get("recent_signals", []):
        sid = s.get("signal_id", "")
        if sid == sig_id or sid.startswith(sig_id):
            return s
    return None


def _build_risk_text() -> str:
    cfg   = get_config()
    state = _app_state
    open_trades    = state.get("open_trades", 0)
    open_calls     = state.get("open_calls", 0)
    open_puts      = state.get("open_puts", 0)
    daily_prem     = state.get("daily_premium", 0.0)
    loss_streak    = state.get("loss_streak", 0)
    stress_blocked = state.get("stress_blocked", False)
    stress_reason  = state.get("stress_reason", "")
    event_risk     = state.get("event_risk_active", False)
    event_reason   = state.get("event_risk_reason", "")
    eth_spot       = state.get("eth_spot", 0.0)
    dvol_rank      = state.get("dvol_rank", 0.0)
    perf_summary   = state.get("performance_summary")
    total_pnl      = getattr(perf_summary, "total_pnl_usd", 0.0) if perf_summary else 0.0

    max_trades = cfg.portfolio.max_concurrent_trades
    max_prem   = cfg.portfolio.max_daily_premium_risk_usd
    max_streak = cfg.portfolio.loss_streak_threshold

    block_lines = []
    if stress_blocked:
        block_lines.append(f"🚫 *Stress Block:* {stress_reason}")
    if event_risk:
        block_lines.append(f"⚠️ *Event Risk:* {event_reason}")
    if not block_lines:
        block_lines.append("✅ No active blocks")

    lines = [
        "⚠️ *Risk Exposure*",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"ETH: ${eth_spot:,.0f}  |  DVOL Rank: {dvol_rank:.0f}%",
        "",
        "📂 *Positions*",
        f"Open: {open_trades}/{max_trades}  {_bar(open_trades, max_trades)}",
        f"  ↑ Calls: {open_calls}  ↓ Puts: {open_puts}",
        "",
        "💸 *Daily Premium at Risk*",
        f"${daily_prem:.0f} / ${max_prem:.0f}  {_bar(daily_prem, max_prem)}",
        "",
        "🔥 *Loss Streak*",
        f"{loss_streak}/{max_streak}  {_bar(loss_streak, max_streak)}",
        "",
        f"📊 *Cumulative PnL:* ${total_pnl:+.0f}",
        "",
    ] + block_lines
    return "\n".join(lines)


def _build_regime_text() -> str:
    try:
        from app.engine.regime_tracker import get_regime_tracker
        return get_regime_tracker().format_telegram()
    except Exception:
        pass
    regime = _app_state.get("regime", "UNKNOWN")
    r_em = _REGIME_EMOJI.get(regime, "🔵")
    return (
        f"🌐 *Regime*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"{r_em} `{regime}`\n"
        f"_(Regime tracker not yet active — run a scan first)_"
    )


def _fmt_signal_detail(s: dict) -> str:
    grade  = s.get("grade", "—")
    g_em   = _GRADE_EMOJI.get(grade, "⚪")
    inst   = s.get("instrument_name", "—")
    score  = s.get("score", 0)
    bias   = s.get("bias", "—")
    regime = s.get("regime", "—")
    strat  = s.get("strategy", "—").replace("_", " ").title()
    entry  = s.get("adjusted_entry_price") or s.get("entry_price", 0)
    t1     = s.get("target_1_price", 0)
    t2     = s.get("target_2_price", 0)
    sl     = s.get("stop_loss_price", 0)
    iv     = s.get("mark_iv", 0)
    dvol   = s.get("dvol_rank_30d", 0)
    rr     = s.get("risk_reward", 0)
    dte    = s.get("dte", "—")
    status = s.get("status", "OPEN")
    pnl    = s.get("pnl_usd")
    pnl_str = f"  PnL: ${pnl:+.2f}" if pnl is not None else ""
    sig_id = s.get("signal_id", "—")

    def pct(a, b):
        try:
            return f"{(a/b - 1)*100:.0f}%"
        except Exception:
            return "—"

    lines = [
        f"{g_em} *Signal Detail — {inst}*",
        f"━━━━━━━━━━━━━━━━━━━━━━",
        f"ID: `{sig_id}`",
        f"Grade: *{grade}*  Score: {score:.1f}/100",
        f"Strategy: {strat}",
        f"Bias: {_BIAS_EMOJI.get(bias,'')}{bias}  Regime: `{regime}`",
        f"Status: {status}{pnl_str}",
        "",
        "💰 *Entry & Exits*",
        f"Entry: `{entry:.4f}`  DTE: {dte}",
        f"T1:    `{t1:.4f}`  (+{pct(t1,entry)})" if entry and t1 else "T1: —",
        f"T2:    `{t2:.4f}`  (+{pct(t2,entry)})" if entry and t2 else "T2: —",
        f"SL:    `{sl:.4f}`  (-{pct(entry,sl) if sl else '—'})" if entry and sl else "SL: —",
        f"R/R:   {rr:.1f}:1",
        "",
        "📊 *Volatility*",
        f"IV: {iv:.1f}%  DVOL Rank: {dvol:.0f}%",
    ]
    return "\n".join(lines)


def _fmt_backtest(result: dict, label: str) -> str:
    trades = result.get("trades", 0)
    wins   = result.get("wins", 0)
    losses = result.get("losses", 0)
    wr     = result.get("win_rate", 0.0) * 100
    pnl    = result.get("total_pnl", 0.0)
    dd     = result.get("max_drawdown", 0.0)
    sh     = result.get("sharpe", result.get("sharpe_ratio", 0.0))
    pf     = result.get("profit_factor", 0.0)
    pnl_sign = "+" if pnl >= 0 else ""
    return (
        f"📊 *Quick Backtest*\n"
        f"Filter: _{label}_\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Trades: {trades}  (W:{wins} L:{losses})\n"
        f"Win Rate: {wr:.1f}%\n"
        f"Total PnL: {pnl_sign}${pnl:.0f}\n"
        f"Max DD: ${dd:.0f}  PF: {pf:.2f}  Sharpe: {sh:.2f}"
    )


# ── Route registration ─────────────────────────────────────────────────────

def register_user_handlers(dp: Dispatcher) -> None:  # noqa: C901
    router = Router()

    @router.message(Command("start"))
    async def cmd_start(message: Message) -> None:
        cfg  = get_config()
        mode = "📄 Paper Mode" if cfg.paper_mode else "🔴 Live Mode"
        await message.answer(
            f"👋 *ETH Options Signal Bot*  —  {mode}\n"
            f"━━━━━━━━━━━━━━━━━━━━━━\n\n"
            f"*Market Commands*\n"
            f"/status      — Portfolio & market state\n"
            f"/signals     — Last 5 signals _(interactive)_\n"
            f"/risk        — Risk exposure meters\n"
            f"/regime      — Multi-TF regime alignment\n"
            f"/rolling     — 7d / 30d risk-adjusted stats\n\n"
            f"*Performance Commands*\n"
            f"/performance — Win rate, PnL, expectancy\n"
            f"/backtest    — Conservative preset backtest\n\n"
            f"*📋 Trade Commands*\n"
            f"/trades      — List open & recent closed trades\n"
            f"/close <id>  — Force-close an open paper trade\n\n"
            f"*Alert Commands*\n"
            f"/alerts      — Recent system alerts\n"
            f"/watchlist   — Active watchlist items\n\n"
            f"*🤖 AI Commands*\n"
            f"/ask \\<question\\> — Chat with AI about the market\n"
            f"/aibrief     — Today's AI market briefing\n"
            f"/sentiment   — ETH sentiment analysis\n"
            f"/aistatus    — AI provider status & memory\n"
            f"/clearai     — Clear AI conversation history\n",
            parse_mode="Markdown",
        )

    @router.message(Command("status"))
    async def cmd_status(message: Message) -> None:
        cfg   = get_config()
        state = _app_state
        text  = format_status(
            open_trades   = state.get("open_trades", 0),
            open_calls    = state.get("open_calls", 0),
            open_puts     = state.get("open_puts", 0),
            daily_signals = state.get("daily_signals", 0),
            daily_premium = state.get("daily_premium", 0.0),
            loss_streak   = state.get("loss_streak", 0),
            stress_blocked= state.get("stress_blocked", False),
            stress_reason = state.get("stress_reason"),
            eth_spot      = state.get("eth_spot", 0.0),
            dvol_rank     = state.get("dvol_rank", 50.0),
            paper_mode    = cfg.paper_mode,
        )
        await message.answer(text, parse_mode="Markdown")

    @router.message(Command("performance"))
    async def cmd_performance(message: Message) -> None:
        summary = _app_state.get("performance_summary")
        if not summary:
            await message.answer("📭 No performance data yet.")
            return
        await message.answer(format_performance(summary), parse_mode="Markdown")

    @router.message(Command("signals"))
    async def cmd_signals(message: Message) -> None:
        recent = list(reversed(_app_state.get("recent_signals", [])))[:5]
        if not recent:
            await message.answer("📭 No signals recorded yet.")
            return
        await message.answer(
            "📋 *Recent Signals*  _(tap buttons to interact)_",
            parse_mode="Markdown",
        )
        for s in recent:
            sig_id = s.get("signal_id", "")
            text   = _fmt_signal_line(s)
            kb     = signal_keyboard(sig_id) if sig_id else None
            await message.answer(text, parse_mode="Markdown", reply_markup=kb)

    @router.message(Command("risk"))
    async def cmd_risk(message: Message) -> None:
        await message.answer(_build_risk_text(), parse_mode="Markdown", reply_markup=risk_keyboard())

    @router.message(Command("regime"))
    async def cmd_regime(message: Message) -> None:
        await message.answer(_build_regime_text(), parse_mode="Markdown", reply_markup=regime_keyboard())

    @router.message(Command("rolling"))
    async def cmd_rolling(message: Message) -> None:
        try:
            from app.analytics.rolling_stats import RollingStats
            text = RollingStats().format_telegram(_app_state.get("recent_signals", []))
        except Exception as exc:
            log.error("Rolling stats error", error=str(exc))
            text = "❌ Could not compute rolling stats."
        await message.answer(text, parse_mode="Markdown")

    @router.message(Command("backtest"))
    async def cmd_backtest(message: Message) -> None:
        await message.answer("⏳ Running backtest…")
        try:
            from app.engine.quick_backtester import QuickBacktester
            result = QuickBacktester().run(
                signals=_app_state.get("recent_signals", []),
                filters={"grade_filter": ["A+", "A"], "score_min": 70.0},
            )
            text = _fmt_backtest(result, "A+/A, Score ≥ 70")
        except Exception as exc:
            log.error("Backtest error", error=str(exc))
            text = "❌ Backtest failed — check logs."
        await message.answer(text, parse_mode="Markdown")

    @router.message(Command("alerts"))
    async def cmd_alerts(message: Message) -> None:
        try:
            from app.alerts.alert_manager import alert_manager
            recent = alert_manager.get_recent(limit=10)
        except Exception:
            recent = []
        if not recent:
            await message.answer("🔕 No alerts fired yet.")
            return
        _SEV_EMOJI = {"INFO": "ℹ️", "WARNING": "⚠️", "CRITICAL": "🚨"}
        lines = ["🔔 *Recent Alerts*", "━━━━━━━━━━━━━━━━━━━━━━"]
        for a in recent:
            sev  = a.get("severity", "INFO")
            rule = a.get("rule", "—")
            msg  = a.get("message", "")
            ts   = str(a.get("fired_at", ""))[:16]
            lines.append(f"{_SEV_EMOJI.get(sev,'ℹ️')} `{rule}`  {ts}\n   {msg}")
        await message.answer("\n".join(lines), parse_mode="Markdown")

    @router.message(Command("watchlist"))
    async def cmd_watchlist(message: Message) -> None:
        try:
            from app.alerts.watchlist import WatchlistManager
            items = WatchlistManager().list_items()
        except Exception:
            items = []
        if not items:
            await message.answer(
                "👁 *Watchlist is empty.*\n"
                "Tap *Watch* on any signal to start tracking an instrument.",
                parse_mode="Markdown",
            )
            return
        lines = [f"👁 *Watchlist*  ({len(items)} items)", "━━━━━━━━━━━━━━━━━━━━━━"]
        for item in items[:10]:
            label  = item.get("label", "—")
            inst   = item.get("instrument") or "any"
            active = "✅" if item.get("enabled", True) else "⛔"
            score  = item.get("score_min", 0)
            grade  = item.get("grade_min", "B")
            lines.append(f"{active} *{label}*  `{inst}`\n   Grade≥{grade}  Score≥{score:.0f}")
        fired = sum(1 for i in items if i.get("triggered"))
        if fired:
            lines += ["", f"🎯 *Triggered:* {fired} item(s) fired"]
        await message.answer("\n".join(lines), parse_mode="Markdown")

    # ── Callback query handlers ────────────────────────────────────────────

    @router.callback_query(F.data.startswith("sig_detail|"))
    async def cbq_signal_detail(query: CallbackQuery) -> None:
        sig_id = query.data.split("|", 1)[1]
        signal = _find_signal(sig_id)
        if not signal:
            await query.answer("Signal not found.", show_alert=True)
            return
        await query.answer()
        await query.message.answer(_fmt_signal_detail(signal), parse_mode="Markdown")

    @router.callback_query(F.data.startswith("sig_backtest|"))
    async def cbq_signal_backtest(query: CallbackQuery) -> None:
        sig_id = query.data.split("|", 1)[1]
        signal = _find_signal(sig_id)
        await query.answer("Running mini backtest…")
        try:
            from app.engine.quick_backtester import QuickBacktester
            filters: dict = {}
            if signal:
                if signal.get("grade"):   filters["grade_filter"]  = [signal["grade"]]
                if signal.get("bias"):    filters["bias_filter"]   = [signal["bias"]]
                if signal.get("regime"):  filters["regime_filter"] = [signal["regime"]]
            result = QuickBacktester().run(signals=_app_state.get("recent_signals", []), filters=filters)
            label  = f"Grade={signal.get('grade','?')} Bias={signal.get('bias','?')}" if signal else "Custom"
            text   = _fmt_backtest(result, label)
        except Exception as exc:
            text = f"❌ Backtest failed: {exc}"
        await query.message.answer(text, parse_mode="Markdown")

    @router.callback_query(F.data.startswith("sig_dismiss|"))
    async def cbq_signal_dismiss(query: CallbackQuery) -> None:
        await query.answer("Dismissed.")
        await query.message.edit_reply_markup(reply_markup=None)

    @router.callback_query(F.data.startswith("watch_add|"))
    async def cbq_watch_add(query: CallbackQuery) -> None:
        sig_id = query.data.split("|", 1)[1]
        signal = _find_signal(sig_id)
        if not signal:
            await query.answer("Signal not found.", show_alert=True)
            return
        try:
            from app.alerts.watchlist import WatchlistManager
            item = {
                "label":      signal.get("instrument_name", sig_id),
                "instrument": signal.get("instrument_name"),
                "grade_min":  signal.get("grade", "B"),
                "score_min":  max(float(signal.get("score", 60)) - 10, 50.0),
                "bias":       signal.get("bias"),
                "one_shot":   False,
            }
            watch_id = WatchlistManager().add(item)
            await query.answer(f"✅ Watching ({watch_id})", show_alert=False)
        except Exception as exc:
            await query.answer(f"❌ {exc}", show_alert=True)

    @router.callback_query(F.data == "risk_refresh")
    async def cbq_risk_refresh(query: CallbackQuery) -> None:
        await query.answer("Refreshed.")
        text = _build_risk_text()
        try:
            await query.message.edit_text(text, parse_mode="Markdown", reply_markup=risk_keyboard())
        except Exception:
            await query.message.answer(text, parse_mode="Markdown", reply_markup=risk_keyboard())

    @router.callback_query(F.data == "regime_refresh")
    async def cbq_regime_refresh(query: CallbackQuery) -> None:
        await query.answer("Refreshed.")
        text = _build_regime_text()
        try:
            await query.message.edit_text(text, parse_mode="Markdown", reply_markup=regime_keyboard())
        except Exception:
            await query.message.answer(text, parse_mode="Markdown", reply_markup=regime_keyboard())

    @router.callback_query(F.data.startswith("alert_ack|"))
    async def cbq_alert_ack(query: CallbackQuery) -> None:
        rule = query.data.split("|", 1)[1]
        await query.answer(f"✅ '{rule}' acknowledged.", show_alert=False)
        await query.message.edit_reply_markup(reply_markup=None)

    # ── AI Commands ────────────────────────────────────────────────────────

    @router.message(Command("ask"))
    async def cmd_ask(message: Message) -> None:
        """Chat with the AI about the market, signals, or anything trading-related."""
        question = message.text.replace("/ask", "", 1).strip()
        if not question:
            await message.answer(
                "💬 *Ask the AI anything:*\n"
                "`/ask What does the current vol regime mean for calls?`\n"
                "`/ask Which signals performed best this week?`\n"
                "`/ask Should I be buying or selling premium right now?`",
                parse_mode="Markdown",
            )
            return

        thinking_msg = await message.answer("🤖 _Thinking…_", parse_mode="Markdown")

        try:
            from app.ai import get_ai_manager
            from app.ai.ai_tools import run_tool_loop

            ai = get_ai_manager()
            if not ai.any_authenticated:
                await thinking_msg.edit_text(
                    "⚠️ *No AI provider connected.*\n"
                    "Visit the dashboard → 🤖 AI to connect Gemini or OpenAI.",
                    parse_mode="Markdown",
                )
                return

            user_id = str(message.from_user.id) if message.from_user else "telegram_user"
            response = await run_tool_loop(
                ai_manager=ai,
                initial_prompt=question,
                user_id=user_id,
                system=(
                    "You are an expert ETH options trading AI assistant integrated into "
                    "an automated signal bot. You have access to live market data, recent "
                    "signals, and portfolio state via tools. Be concise (Telegram limit). "
                    "Use Markdown formatting. Focus on actionable insights."
                ),
                max_rounds=4,
                include_memory_context=True,
            )

            # Telegram max 4096 chars
            if len(response) > 3800:
                response = response[:3800] + "\n\n_(truncated — see dashboard for full response)_"

            await thinking_msg.edit_text(
                f"🤖 *AI Answer:*\n\n{response}",
                parse_mode="Markdown",
            )

        except Exception as exc:
            log.error("AI /ask command error", error=str(exc))
            await thinking_msg.edit_text(
                f"❌ AI error: {str(exc)[:200]}",
                parse_mode="Markdown",
            )

    @router.message(Command("aibrief"))
    async def cmd_aibrief(message: Message) -> None:
        """Generate or retrieve today's AI market briefing."""
        msg = await message.answer("📋 _Generating daily briefing…_", parse_mode="Markdown")

        try:
            from app.ai import get_ai_manager
            from app.ai.ai_briefing import get_or_generate_briefing

            ai = get_ai_manager()
            if not ai.any_authenticated:
                await msg.edit_text(
                    "⚠️ *No AI provider connected.*\n"
                    "Visit the dashboard → 🤖 AI page to connect.",
                    parse_mode="Markdown",
                )
                return

            state = _app_state
            text = await get_or_generate_briefing(
                eth_spot    = state.get("eth_spot", 0),
                dvol_rank   = state.get("dvol_rank_30d", 0),
                bias        = state.get("bias", "UNKNOWN"),
                regime      = state.get("regime", "UNKNOWN"),
                vol_regime  = state.get("vol_regime", "UNKNOWN"),
                iv_rv_ratio = state.get("iv_rv_ratio", 0),
            )

            if not text:
                await msg.edit_text("⚠️ Briefing generation failed. Try again later.")
                return

            if len(text) > 3800:
                text = text[:3800] + "\n\n_(see dashboard for full briefing)_"

            await msg.edit_text(
                f"📋 *Daily AI Briefing*\n\n{text}",
                parse_mode="Markdown",
            )

        except Exception as exc:
            log.error("AI /aibrief error", error=str(exc))
            await msg.edit_text(f"❌ Briefing error: {str(exc)[:200]}")

    @router.message(Command("sentiment"))
    async def cmd_sentiment(message: Message) -> None:
        """Get AI-powered ETH market sentiment analysis."""
        msg = await message.answer("📊 _Analysing sentiment…_", parse_mode="Markdown")

        try:
            from app.ai.ai_sentiment import get_sentiment_engine
            result = await get_sentiment_engine().get_sentiment()
            await msg.edit_text(result.to_telegram(), parse_mode="Markdown")

        except Exception as exc:
            log.error("AI /sentiment error", error=str(exc))
            await msg.edit_text(f"❌ Sentiment error: {str(exc)[:200]}")

    @router.message(Command("aistatus"))
    async def cmd_aistatus(message: Message) -> None:
        """Show AI provider authentication status."""
        try:
            from app.ai import get_ai_manager
            from app.ai.ai_memory import get_memory

            ai  = get_ai_manager()
            mem = get_memory()
            status = ai.status_dict()
            stats  = mem.signal_stats()
            briefing = mem.today_briefing()

            g_status = "✅ Connected" if status["providers"]["gemini"]["authenticated"] else "❌ Not connected"
            o_status = "✅ Connected" if status["providers"]["openai"]["authenticated"] else "❌ Not connected"
            active   = status.get("active_provider") or "None"

            text = (
                f"🤖 *AI Integration Status*\n"
                f"━━━━━━━━━━━━━━━━━━\n"
                f"Active Provider: *{active.upper() if active != 'None' else 'None'}*\n\n"
                f"🔷 Gemini: {g_status}\n"
                f"🟢 OpenAI: {o_status}\n\n"
                f"*Memory Stats:*\n"
                f"• Signals tracked: {stats['total']}\n"
                f"• Win rate: {stats['win_rate']:.0f}%\n"
                f"• Avg AI confidence: {stats['avg_ai_confidence']:.0f}/100\n"
                f"• Today's briefing: {'✅ Ready' if briefing else '❌ Not generated'}\n\n"
                f"_Commands: /ask /aibrief /sentiment /clearai_"
            )
            await message.answer(text, parse_mode="Markdown")

        except Exception as exc:
            await message.answer(f"❌ Error: {str(exc)[:200]}")

    @router.message(Command("clearai"))
    async def cmd_clearai(message: Message) -> None:
        """Clear AI conversation history for this user."""
        try:
            from app.ai.ai_memory import get_memory
            user_id = str(message.from_user.id) if message.from_user else "telegram_user"
            get_memory().clear_conv(user_id)
            await message.answer("✅ AI conversation history cleared.", parse_mode="Markdown")
        except Exception as exc:
            await message.answer(f"❌ Error: {str(exc)[:200]}")

    # ── /trades — Show open paper trades ──────────────────────────────────

    @router.message(Command("trades"))
    async def cmd_trades(message: Message) -> None:
        """List open and recent closed paper trades."""
        try:
            from app.database.repository import Repository
            repo = Repository()
            await repo.init_db()
            open_trades  = await repo.get_open_trades()
            closed_trades = await repo.get_closed_trades(limit=5)
            await repo.close()

            lines = ["📋 *Paper Trades*\n━━━━━━━━━━━━━━━━━━━━━━"]

            if open_trades:
                lines.append(f"\n🟢 *Open Trades* ({len(open_trades)})")
                for t in open_trades:
                    dur = ""
                    if t.entry_dt:
                        from app.utils.time_utils import utcnow
                        hrs = (utcnow() - t.entry_dt).total_seconds() / 3600
                        dur = f" · {hrs:.1f}h"
                    lines.append(
                        f"`{t.instrument_name}`\n"
                        f"  {t.grade or '?'} · Entry ${t.entry_price:.4f}{dur}\n"
                        f"  ID #{t.id} · /close\\_{t.id}"
                    )
            else:
                lines.append("\n🟢 *Open Trades*: None")

            if closed_trades:
                lines.append(f"\n📊 *Last {len(closed_trades)} Closed*")
                for t in closed_trades:
                    pnl = t.total_pnl_usd or 0
                    sign = "+" if pnl >= 0 else ""
                    icon = "✅" if t.outcome == "WIN" else "❌" if t.outcome == "LOSS" else "⚪"
                    lines.append(
                        f"{icon} `{t.instrument_name}` {sign}${pnl:.2f}"
                    )

            lines.append(f"\n_Dashboard: /trades page_")
            await message.answer("\n".join(lines), parse_mode="Markdown")

        except Exception as exc:
            await message.answer(f"❌ Error fetching trades: {str(exc)[:200]}")

    # ── /close_<id> — Force-close a specific paper trade ──────────────────

    @router.message(Command("close"))
    async def cmd_close(message: Message) -> None:
        """Force-close a paper trade. Usage: /close <trade_id>"""
        text  = message.text or ""
        parts = text.strip().split()
        if len(parts) < 2:
            await message.answer("Usage: `/close <trade_id>`\nGet trade IDs from /trades", parse_mode="Markdown")
            return
        try:
            trade_id = int(parts[1].lstrip("#"))
        except ValueError:
            await message.answer("❌ Trade ID must be a number. Example: `/close 42`", parse_mode="Markdown")
            return

        try:
            from app.database.repository import Repository
            from app.utils.time_utils import utcnow
            from sqlalchemy import update
            from app.database.models import TradeRecord

            repo = Repository()
            await repo.init_db()
            async with repo._session() as session:
                stmt = (
                    update(TradeRecord)
                    .where(TradeRecord.id == trade_id)
                    .where(TradeRecord.status == "OPEN")
                    .values(
                        status="CLOSED",
                        exit_dt=utcnow(),
                        exit_reason="MANUAL_TELEGRAM",
                        outcome="BREAKEVEN",
                        pnl_usd=0.0,
                        total_pnl_usd=0.0,
                    )
                )
                result = await session.execute(stmt)
                await session.commit()
            await repo.close()

            if result.rowcount == 0:
                await message.answer(f"❌ Trade #{trade_id} not found or already closed.")
            else:
                await message.answer(
                    f"✅ Trade *#{trade_id}* manually closed.\n"
                    f"_Recorded as BREAKEVEN — no live position was affected._",
                    parse_mode="Markdown",
                )
        except Exception as exc:
            await message.answer(f"❌ Error closing trade: {str(exc)[:200]}")

    dp.include_router(router)
