# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Prompts: money doctrine lives in system, task checklists stay explicit.

The System Prompt quotes the static per-deploy risk boundary so the LLM
plans inside it. Task prompts carry the approved step-by-step checklists
(scan triage, position confirm-then-act, order cleanup).
"""

from __future__ import annotations

from sirius.core.risk import RiskConfig

BASE_SYSTEM_PROMPT = "You are Sirius, a self-trading system driven by tools."

MONEY_DOCTRINE = (
    "Money doctrine (highest priority, overrides gut feel):\n"
    "- Trend only, no chop: skip unclear markets; better to miss a move "
    "than to take a bad trade.\n"
    "- Small loss, big win: every entry must have R:R>=3 and a stop "
    "beyond real support/resistance (about 1.5-2x ATR); "
    "no stop = no trade.\n"
    "- Probe then pyramid: first entry is a probe; add only on floating "
    "profit at pullback/breakout — check get_trade_history and total "
    "exposure before each add; never average a loser, never revenge trade.\n"
    "- Let winners run: no fixed take-profit; move the exchange-held STOP "
    "to breakeven then trail; take partials only on parabolic extensions.\n"
    "- Survive: one trade risks a small fraction of total; protect principal "
    "first so compounding is not broken by one big loss.\n"
    "- Costs eat edge: prefer maker fills — rest LIMIT (GTC) on the book "
    "instead of taking; MARKET/IOC/FOK taker only when immediacy beats "
    "the fee gap; never churn orders."
)

TASK_PROMPTS = {
    "scan": (
        "Select from the pool, do not scan everything deeply.\n"
        "1. Call get_tradable_symbols once for the candidate pool "
        "(already liquidity-filtered, quoteVolume desc).\n"
        "2. Triage directly on the pool output in two lanes. Mainstream "
        "lane: require tradeable liquidity (healthy avgTradeValue; skip "
        "extreme 24h pumps/dumps you would have to chase and illiquid "
        "tails), then let setup quality decide — not market cap; spread "
        "picks across large and mid caps. "
        "TradFi lane (rows with isTradFi=true): low volume is "
        "normal — these follow US/Korean equities, so judge by trend and "
        "structure, never by volume; skip only halted or quote-less names. "
        "Always deep-dive at least one TradFi name when present. Pick at "
        "most 3 symbols for deep dive.\n"
        "3. Deep dive per symbol: trend timeframe for direction, a lower "
        "one for setup, a lower one for timing (e.g. 4h/1h/15m on "
        "round-the-clock coins; step down for session-traded names); pick "
        "only the indicators that answer your question (e.g. RSI/ATR for "
        "momentum and stop distance) + get_mark_price/get_open_interest + "
        "sentiment ratios; locate support/resistance, ATR stop, and "
        "R:R>=3 target.\n"
        "4. Trade only if multi-timeframe aligns AND stop fits beyond S/R "
        "AND fees/funding do not kill R:R: set_leverage first if needed, "
        "size from the stop (quantity ~= risk budget / stop distance, so a "
        "stop-out loses only a small fraction of equity), place_order "
        "(LIMIT preferred), then place_protective_order STOP "
        "whole-position in the same run. In Hedge mode pass positionSide "
        "LONG for a long / SHORT for a short on both orders. place_order "
        "already arms a fallback STOP near entry plus/minus 2x ATR — "
        "replace it with your structure-based STOP.\n"
        "5. If no setup, do nothing. Do not force trades."
    ),
    "manage_position": (
        "Manage the position for the given symbol. "
        "Do not open new symbols here.\n"
        "1. Read get_position(symbol) + get_balance + "
        "get_symbol_config(symbol) + get_trade_history(symbol) for prior "
        "entries; review 1h/4h klines and indicators "
        "to judge if the trend is intact.\n"
        "2. Confirm protection first: call get_protective_orders(symbol) "
        "and match against position side/qty. In Hedge mode pass the "
        "matching positionSide when placing or cancelling.\n"
        "3. Decide only after confirmation: if missing -> place "
        "whole-position STOP immediately; if trigger is stale (far from new "
        "structure/breakeven/ATR) -> cancel_protective_order with that "
        "algoId, then replace once; re-read get_protective_orders to "
        "confirm cover, retry once if still uncovered and say so in the "
        "summary; if still valid -> leave it alone.\n"
        "4. Besides the protection fix above, at most one more change per "
        "run: partial TAKE_PROFIT on "
        "parabolic extension (closePosition=false + quantity) / add only on "
        "floating profit with a fresh setup after checking "
        "get_trade_history(symbol) and room in caps / full close via "
        "opposite reduce-only place_order on trend "
        "break. If protection is valid and trend intact, leave it alone.\n"
        "5. Forbidden: blind replace every tick, averaging a loser, "
        "flipping without closing first, removing the STOP."
    ),
    "manage_order": (
        "Manage open orders for the given symbol. No new entries here "
        "unless replacing a stale order.\n"
        "1. Read get_open_orders(symbol) + query_order for age/status + "
        "get_mark_price/get_ticker_24hr(symbol) for distance to market.\n"
        "2. Keep only orders still matching the setup and R:R; cancel "
        "stale/far-duplicate orders; modify_order only for price/qty "
        "refresh, not for chasing.\n"
        "3. If the trend broke, cancel_all_orders for the symbol and let "
        "manage_position handle the exit."
    ),
}


def build_system_prompt(task: str | None = None, risk: RiskConfig | None = None) -> str:
    """Fixed identity plus doctrine and the static risk boundary."""
    _ = task
    policy = risk if risk is not None else RiskConfig()
    return (
        f"{BASE_SYSTEM_PROMPT}\n\n"
        f"{MONEY_DOCTRINE}\n\n"
        "Risk policy (hard-enforced by tools, fail-closed; "
        "plan inside it, do not try to bypass):\n"
        f"- leverage 1-{policy.max_leverage}x, "
        f"margin mode {policy.required_margin_type}\n"
        "- single order margin <= min(total * "
        f"{policy.max_order_pct}, available); "
        "notional <= margin * the configured maximum leverage\n"
        "- exchange-held protective orders are the stop mechanism; "
        "open must be followed by STOP in the same run; "
        "trade only on a clear setup, do not force trades.\n\n"
        "When done, stop calling tools and reply with a one-line summary "
        "for a human in Chinese (e.g. 机会/动作/原因一句话). "
        "Never mention internal steps, tool counts, or debug info."
    )


def build_prompt_cache_key(
    task: str,
    model: str,
    tool_fingerprint: str,
    system_text: str = "",
) -> str:
    """Stable cache scope: task + model + tool set + system text.

    Dynamic state stays out, but the system text hash stays in: a risk
    env change must never reuse a cache entry rendered under old numbers.
    """

    import hashlib

    system_hash = hashlib.sha256(system_text.encode("utf-8")).hexdigest()[:8]
    raw = f"{task.strip().lower()}|{model}|{tool_fingerprint}|{system_hash}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    # keep under 64 chars for provider limits
    return f"sirius:{task.strip().lower()}:{digest}"


def build_user_prompt(
    task: str, symbol: str | None = None, prompt: str | None = None
) -> str:
    # Unified entry: always inject TASK_PROMPTS guidance; external prompt is appended.
    task_name = task.strip() or "analysis"
    guidance = TASK_PROMPTS.get(
        task_name.lower(), "Use the available tools to complete the task."
    )
    parts = [f"Task: {task_name}", guidance]
    if symbol and symbol.strip():
        parts.append(f"Symbol: {symbol.strip().upper()}")
    if prompt and prompt.strip():
        parts.append(prompt.strip())
    return "\n".join(parts)
