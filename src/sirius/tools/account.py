"""Account tools (read-only)."""

from __future__ import annotations

from typing import Any

from .registry import ToolContext, ToolParam, ToolResult, tool


@tool(
    code="get_balance",
    description="Futures account balance: wallet, available and margin totals.",
    params=[],
    concurrency_safe=True,
)
async def get_balance(args: dict[str, Any], ctx: ToolContext) -> Any:
    _ = args
    deps = ctx.require_deps()
    try:
        return await deps.client.get_account_summary()
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="get_commission",
    description="Maker/taker commission rates for a symbol.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT",
            required=True,
        )
    ],
    concurrency_safe=True,
)
async def get_commission(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    try:
        return await ctx.require_deps().client.get_commission_rate(
            str(symbol).strip().upper()
        )
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="get_position_mode",
    description="Query position mode. dualSidePosition: true=HEDGE mode (requires LONG/SHORT), false=ONE_WAY (requires BOTH)",
    params=[],
    concurrency_safe=True,
)
async def get_position_mode(args: dict[str, Any], ctx: ToolContext) -> Any:
    try:
        return await ctx.require_deps().client.get_position_mode()
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="get_symbol_config",
    description="Symbol leverage and margin-type configuration. Omit symbol for all (large payload).",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT",
        )
    ],
    concurrency_safe=True,
)
async def get_symbol_config(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    if symbol is None:
        sym = None
    elif not isinstance(symbol, str) or not symbol.strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol must not be empty")
    else:
        sym = symbol.strip().upper()
    try:
        return await ctx.require_deps().client.get_symbol_config(sym)
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="get_leverage_bracket",
    description="Leverage brackets by notional. Omit symbol for all (large payload).",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT",
        )
    ],
    concurrency_safe=True,
)
async def get_leverage_bracket(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    if symbol is None:
        sym = None
    elif not isinstance(symbol, str) or not symbol.strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol must not be empty")
    else:
        sym = symbol.strip().upper()
    try:
        return await ctx.require_deps().client.get_leverage_bracket(sym)
    except Exception as exc:
        return ToolResult.fail(str(exc))
