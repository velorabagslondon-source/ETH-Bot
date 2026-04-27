"""
app/ai/ai_tools.py

AI Tool / Function Calling Framework.

The AI can invoke these tools during a conversation or analysis to
retrieve live data. Implemented as a Python-side tool execution loop
(works with both Gemini and OpenAI via JSON tool-call patterns).

Available tools:
  get_eth_price       — Current ETH/USD spot price and 24h change
  get_portfolio        — Current open positions and PnL
  get_recent_signals   — Last N signals with grades and status
  get_market_regime    — Current bias, regime, vol regime, DVOL rank
  get_signal_detail    — Full details for a specific signal_id
  get_performance_stats — Win rate, expectancy, Sharpe
  search_crypto_news   — Fetch recent ETH/crypto headlines (no API key needed)
  get_fear_greed       — Crypto Fear & Greed Index (alternative.me)
  run_quick_backtest   — Run backtest on recent signals with given filters
  get_ai_memory_stats  — AI's own prediction accuracy and memory stats

Usage pattern:
  The AI receives a system prompt that explains the tools.
  When the AI wants to call a tool it returns JSON like:
    {"tool": "get_eth_price", "args": {}}
  The executor runs the tool and feeds the result back.
  This loops up to MAX_TOOL_ROUNDS times.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Dict, List, Optional

import aiohttp

from app.logger import get_logger

log = get_logger("ai.tools")

MAX_TOOL_ROUNDS = 5   # Max tool call iterations per conversation turn

# ── Tool registry ──────────────────────────────────────────────────────────

TOOL_DEFINITIONS = """
You have access to the following tools. To call a tool, respond ONLY with JSON:
{"tool": "<tool_name>", "args": {<args>}}

Available tools:
- get_eth_price         → {} — current ETH price, 24h change, volume
- get_portfolio         → {} — open trades, PnL, exposure
- get_recent_signals    → {"n": 5} — last N signals with grade/status
- get_market_regime     → {} — bias, regime, vol regime, DVOL rank
- get_signal_detail     → {"signal_id": "SIG-001"} — full signal breakdown
- get_performance_stats → {} — win rate, expectancy, total PnL
- search_crypto_news    → {"query": "ETH options"} — recent headlines
- get_fear_greed        → {} — Crypto Fear & Greed Index
- get_ai_memory_stats   → {} — AI prediction accuracy stats

When you have enough information to answer, respond normally (no JSON).
"""


async def _tool_get_eth_price(_args: dict) -> dict:
    """Fetch ETH price from CoinGecko (no API key)."""
    try:
        url = "https://api.coingecko.com/api/v3/simple/price"
        params = {
            "ids":             "ethereum",
            "vs_currencies":   "usd",
            "include_24hr_change": "true",
            "include_24hr_vol":    "true",
        }
        async with aiohttp.ClientSession() as s:
            r = await s.get(url, params=params, timeout=aiohttp.ClientTimeout(total=10))
            data = await r.json()
        eth = data.get("ethereum", {})
        return {
            "price_usd":    eth.get("usd", 0),
            "change_24h":   eth.get("usd_24h_change", 0),
            "volume_24h":   eth.get("usd_24h_vol", 0),
            "source":       "CoinGecko",
        }
    except Exception as e:
        return {"error": str(e)}


async def _tool_get_fear_greed(_args: dict) -> dict:
    """Fetch Crypto Fear & Greed Index from alternative.me."""
    try:
        url = "https://api.alternative.me/fng/?limit=3"
        async with aiohttp.ClientSession() as s:
            r = await s.get(url, timeout=aiohttp.ClientTimeout(total=10))
            data = await r.json()
        items = data.get("data", [])
        if items:
            current = items[0]
            yesterday = items[1] if len(items) > 1 else {}
            return {
                "value":          int(current.get("value", 0)),
                "classification": current.get("value_classification", "Unknown"),
                "yesterday_value": int(yesterday.get("value", 0)),
                "yesterday_class": yesterday.get("value_classification", ""),
                "source":         "alternative.me",
            }
        return {"error": "No data"}
    except Exception as e:
        return {"error": str(e)}


async def _tool_search_crypto_news(args: dict) -> dict:
    """Fetch recent crypto/ETH headlines via CryptoPanic (no key for public feed)."""
    query = args.get("query", "ethereum options")
    try:
        url = "https://cryptopanic.com/api/v1/posts/"
        params = {
            "auth_token": "public",
            "currencies":  "ETH",
            "kind":        "news",
            "public":      "true",
        }
        async with aiohttp.ClientSession() as s:
            r = await s.get(url, params=params, timeout=aiohttp.ClientTimeout(total=10))
            data = await r.json()

        results = data.get("results", [])[:8]
        headlines = []
        for item in results:
            headlines.append({
                "title":     item.get("title", ""),
                "published": item.get("published_at", "")[:10],
                "source":    item.get("source", {}).get("title", ""),
                "sentiment": item.get("votes", {}).get("positive", 0) - item.get("votes", {}).get("negative", 0),
            })
        return {"headlines": headlines, "count": len(headlines)}
    except Exception as e:
        # Fallback: return placeholder
        return {"headlines": [], "count": 0, "error": str(e)}


async def _tool_get_portfolio(_args: dict) -> dict:
    """Read current portfolio state from dashboard state."""
    try:
        from app.dashboard.app import _dashboard_state
        state = _dashboard_state
        return {
            "open_trades":      state.get("open_trades", 0),
            "open_calls":       state.get("open_calls", 0),
            "open_puts":        state.get("open_puts", 0),
            "total_delta_usd":  state.get("total_delta_usd", 0),
            "daily_signals":    state.get("daily_signal_count", 0),
            "portfolio_mode":   state.get("portfolio_mode", "UNKNOWN"),
        }
    except Exception as e:
        return {"error": str(e)}


async def _tool_get_recent_signals(args: dict) -> dict:
    """Read recent signals from AI memory."""
    try:
        from app.ai.ai_memory import get_memory
        n = min(int(args.get("n", 5)), 15)
        sigs = get_memory().get_recent_signals(n)
        return {
            "signals": [
                {
                    "id":       s.signal_id,
                    "instrument": s.instrument,
                    "grade":    s.grade,
                    "score":    round(s.score, 1),
                    "strategy": s.strategy,
                    "bias":     s.bias,
                    "outcome":  s.outcome or "OPEN",
                    "ai_conf":  s.ai_confidence,
                }
                for s in reversed(sigs)
            ],
            "count": len(sigs),
        }
    except Exception as e:
        return {"error": str(e)}


async def _tool_get_market_regime(_args: dict) -> dict:
    """Get current market regime from dashboard state."""
    try:
        from app.dashboard.app import _dashboard_state
        state = _dashboard_state
        return {
            "bias":        state.get("bias", "UNKNOWN"),
            "regime":      state.get("regime", "UNKNOWN"),
            "vol_regime":  state.get("vol_regime", "UNKNOWN"),
            "dvol_rank":   state.get("dvol_rank_30d", 0),
            "eth_spot":    state.get("eth_spot", 0),
            "iv_rv_ratio": state.get("iv_rv_ratio", 0),
        }
    except Exception as e:
        return {"error": str(e)}


async def _tool_get_performance_stats(_args: dict) -> dict:
    """Get performance stats from AI memory."""
    try:
        from app.ai.ai_memory import get_memory
        stats = get_memory().signal_stats()
        # Also read from dashboard state
        from app.dashboard.app import _dashboard_state
        state = _dashboard_state
        return {
            **stats,
            "total_pnl_pct": state.get("total_pnl_pct", 0),
            "sharpe_ratio":  state.get("sharpe_ratio", 0),
            "expectancy":    state.get("expectancy", 0),
        }
    except Exception as e:
        return {"error": str(e)}


async def _tool_get_signal_detail(args: dict) -> dict:
    """Look up a specific signal from AI memory."""
    try:
        from app.ai.ai_memory import get_memory
        sid = args.get("signal_id", "")
        all_sigs = get_memory().get_recent_signals(MAX_TOOL_ROUNDS * 4)
        for s in all_sigs:
            if s.signal_id == sid or sid in s.signal_id:
                return {
                    "signal_id":    s.signal_id,
                    "instrument":   s.instrument,
                    "grade":        s.grade,
                    "score":        s.score,
                    "strategy":     s.strategy,
                    "bias":         s.bias,
                    "regime":       s.regime,
                    "eth_spot":     s.eth_spot,
                    "entry_price":  s.entry_price,
                    "ai_confidence": s.ai_confidence,
                    "outcome":      s.outcome,
                    "pnl_pct":      s.pnl_pct,
                    "generated_at": s.generated_at,
                }
        return {"error": f"Signal {sid} not found in memory"}
    except Exception as e:
        return {"error": str(e)}


async def _tool_get_ai_memory_stats(_args: dict) -> dict:
    """Return AI's own memory statistics."""
    try:
        from app.ai.ai_memory import get_memory
        mem = get_memory()
        stats = mem.signal_stats()
        regime_history = mem.get_regime_history(5)
        return {
            **stats,
            "regime_trend": [
                {"bias": r.bias, "regime": r.regime, "ts": r.timestamp[:16]}
                for r in regime_history
            ],
            "last_briefing": mem.latest_briefing() and mem.latest_briefing().get("date"),
        }
    except Exception as e:
        return {"error": str(e)}


async def _tool_run_quick_backtest(args: dict) -> dict:
    """Run a quick backtest on recent signals."""
    try:
        from app.engine.quick_backtester import QuickBacktester
        bt = QuickBacktester()
        filters = args.get("filters", {})
        result = bt.run(signals=[], filters=filters)  # Will use stored signals
        return {
            "total_signals": result.get("total_signals", 0),
            "win_rate":      result.get("win_rate", 0),
            "avg_return":    result.get("avg_return", 0),
            "sharpe":        result.get("sharpe", 0),
        }
    except Exception as e:
        return {"backtest": "unavailable", "error": str(e)}


# ── Tool dispatch table ────────────────────────────────────────────────────

_TOOLS: Dict[str, Callable] = {
    "get_eth_price":         _tool_get_eth_price,
    "get_fear_greed":        _tool_get_fear_greed,
    "search_crypto_news":    _tool_search_crypto_news,
    "get_portfolio":         _tool_get_portfolio,
    "get_recent_signals":    _tool_get_recent_signals,
    "get_market_regime":     _tool_get_market_regime,
    "get_performance_stats": _tool_get_performance_stats,
    "get_signal_detail":     _tool_get_signal_detail,
    "get_ai_memory_stats":   _tool_get_ai_memory_stats,
    "run_quick_backtest":    _tool_run_quick_backtest,
}


async def execute_tool(name: str, args: dict) -> str:
    """Execute a tool by name and return its result as a JSON string."""
    fn = _TOOLS.get(name)
    if fn is None:
        return json.dumps({"error": f"Unknown tool: {name}"})
    try:
        result = await asyncio.wait_for(fn(args), timeout=12)
        return json.dumps(result, default=str)
    except asyncio.TimeoutError:
        return json.dumps({"error": f"Tool {name} timed out"})
    except Exception as e:
        return json.dumps({"error": str(e)})


def parse_tool_call(text: str) -> Optional[tuple[str, dict]]:
    """
    Try to parse a tool call from AI response text.
    Returns (tool_name, args) or None if no tool call detected.
    """
    text = text.strip()
    # Strip markdown fences
    if text.startswith("```"):
        lines = text.split("\n")
        text = "\n".join(lines[1:-1] if lines[-1] == "```" else lines[1:])
        text = text.strip()

    if not text.startswith("{"):
        return None

    try:
        data = json.loads(text)
        if "tool" in data:
            return data["tool"], data.get("args", {})
    except (json.JSONDecodeError, TypeError):
        pass
    return None


async def run_tool_loop(
    ai_manager,
    initial_prompt: str,
    system: str = "",
    user_id: str = "system",
    max_rounds: int = MAX_TOOL_ROUNDS,
    include_memory_context: bool = True,
) -> str:
    """
    Run an AI conversation with tool calling support.

    The loop:
      1. Send prompt to AI
      2. If AI responds with a tool call JSON, execute the tool
      3. Feed tool result back as context
      4. Repeat up to max_rounds
      5. Return the final natural language response

    Args:
        ai_manager:              AIAuthManager instance
        initial_prompt:          The user's question/request
        system:                  System prompt prefix
        user_id:                 For conversation memory tracking
        max_rounds:              Maximum tool call iterations
        include_memory_context:  Prepend bot memory context

    Returns:
        Final AI response text
    """
    from app.ai.ai_memory import get_memory

    memory = get_memory()
    context_parts = []

    if include_memory_context:
        context_parts.append(memory.build_context_block())

    # Build system with tool definitions
    full_system = (
        (system or "You are an expert ETH options trading AI assistant.")
        + "\n\n"
        + TOOL_DEFINITIONS
    )

    # Get conversation history for this user
    conv_history = memory.get_conv_history(user_id, n=8)
    history_text = ""
    if conv_history:
        history_lines = []
        for turn in conv_history:
            history_lines.append(f"{turn.role.upper()}: {turn.content}")
        history_text = "\nCONVERSATION HISTORY:\n" + "\n".join(history_lines) + "\n"

    # Assemble initial prompt
    full_prompt = (
        "\n".join(context_parts)
        + history_text
        + f"\nUSER: {initial_prompt}"
    )

    tool_results_so_far = []
    current_prompt = full_prompt

    for round_num in range(max_rounds):
        # Add tool results from previous rounds
        if tool_results_so_far:
            tool_context = "\n".join(
                f"TOOL {r['tool']} RESULT: {r['result']}"
                for r in tool_results_so_far
            )
            current_prompt = full_prompt + "\n\n" + tool_context + "\n\nNow answer the user's question."

        response = await ai_manager.generate(
            current_prompt,
            max_tokens=1200,
            temperature=0.3,
            system=full_system,
        )

        if response is None:
            return "⚠️ AI provider unavailable. Please check authentication in /ai settings."

        # Check for tool call
        tool_call = parse_tool_call(response)
        if tool_call is None:
            # Final answer — store in memory and return
            memory.add_conv_turn(user_id, "user", initial_prompt)
            memory.add_conv_turn(user_id, "assistant", response[:500])
            return response

        tool_name, tool_args = tool_call
        log.info("AI tool call", tool=tool_name, args=tool_args, round=round_num + 1)

        tool_result = await execute_tool(tool_name, tool_args)
        tool_results_so_far.append({"tool": tool_name, "result": tool_result})

    # Exceeded max rounds — return last response as-is
    return response or "I was unable to complete the analysis within the allowed steps."
