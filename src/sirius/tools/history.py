# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""History tools (read-only; the synced ledger, for add/exit decisions)."""

from __future__ import annotations

from typing import Any

from .registry import ToolContext, ToolParam, ToolResult, tool


def _limit_arg(raw: Any, default: int = 20) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError("limit must be an integer")
    try:
        return max(1, min(100, int(raw)))
    except (TypeError, ValueError):
        raise ValueError("limit must be an integer")


def _symbol_arg(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("symbol must not be empty")
    return raw.strip().upper()


@tool(
    code="get_trade_history",
    description="Past trades from the synced ledger (FIFO entries with entry/exit, PnL, leverage). Check before adding to a position.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT; omit for all",
        ),
        ToolParam(
            name="status",
            type="string",
            description="OPEN, FULL or ALL, default ALL",
            enums=["OPEN", "FULL", "ALL"],
        ),
        ToolParam(
            name="limit",
            type="integer",
            description="Rows, 1-100, default 20",
        ),
    ],
    concurrency_safe=True,
)
async def get_trade_history(args: dict[str, Any], ctx: ToolContext) -> Any:
    store = getattr(ctx.require_deps(), "history", None)
    if store is None:
        return ToolResult.fail("history store unavailable (sync not running?)")
    try:
        symbol = _symbol_arg(args.get("symbol"))
    except ValueError as exc:
        return ToolResult.fail(f"VALIDATION_ERROR: {exc}")
    status = args.get("status")
    if status is None:
        status = "ALL"
    try:
        limit = _limit_arg(args.get("limit"))
    except ValueError as exc:
        return ToolResult.fail(f"VALIDATION_ERROR: {exc}")
    try:
        return await store.list_trade_history(symbol=symbol, status=status, limit=limit)
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="get_order_history",
    description="Recent orders from the synced ledger (placed, filled, cancelled). Review past entries before adding.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT; omit for all",
        ),
        ToolParam(
            name="limit",
            type="integer",
            description="Rows, 1-100, default 20",
        ),
    ],
    concurrency_safe=True,
)
async def get_order_history(args: dict[str, Any], ctx: ToolContext) -> Any:
    store = getattr(ctx.require_deps(), "history", None)
    if store is None:
        return ToolResult.fail("history store unavailable (sync not running?)")
    try:
        symbol = _symbol_arg(args.get("symbol"))
    except ValueError as exc:
        return ToolResult.fail(f"VALIDATION_ERROR: {exc}")
    try:
        limit = _limit_arg(args.get("limit"))
    except ValueError as exc:
        return ToolResult.fail(f"VALIDATION_ERROR: {exc}")
    try:
        return await store.list_order_history(symbol=symbol, limit=limit)
    except Exception as exc:
        return ToolResult.fail(str(exc))
