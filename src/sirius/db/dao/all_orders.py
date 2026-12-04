"""all_orders truth table (UK: symbol + orderId)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from . import _convert as c
from ._upsert import upsert_rows

COLUMNS = (
    "orderId",
    "clientOrderId",
    "symbol",
    "pair",
    "side",
    "type",
    "status",
    "price",
    "avgPrice",
    "origQty",
    "executedQty",
    "cumQuote",
    "cumBase",
    "stopPrice",
    "timeInForce",
    "reduceOnly",
    "closePosition",
    "positionSide",
    "workingType",
    "priceProtect",
    "origType",
    "activatePrice",
    "priceRate",
    "priceMatch",
    "selfTradePreventionMode",
    "goodTillDate",
    "time",
    "updateTime",
)
KEY_COLS = ("symbol", "orderId")


def to_values(row: Mapping[str, Any]) -> tuple[Any, ...]:
    order_id = c.integer(c.pick(row, "orderId", "order_id"))
    symbol = c.text(c.pick(row, "symbol"))
    if order_id is None or not symbol:
        raise ValueError("order row requires orderId and symbol")
    return (
        order_id,
        c.text(c.pick(row, "clientOrderId", "client_order_id")),
        symbol,
        c.text(c.pick(row, "pair")),
        c.text(c.pick(row, "side")),
        c.text(c.pick(row, "type")),
        c.text(c.pick(row, "status")),
        c.decimal(c.pick(row, "price")),
        c.decimal(c.pick(row, "avgPrice", "avg_price")),
        c.decimal(c.pick(row, "origQty", "orig_qty")),
        c.decimal(c.pick(row, "executedQty", "executed_qty")),
        c.decimal(c.pick(row, "cumQuote", "cum_quote")),
        c.decimal(c.pick(row, "cumBase", "cum_base")),
        c.decimal(c.pick(row, "stopPrice", "stop_price")),
        c.text(c.pick(row, "timeInForce", "time_in_force")),
        c.boolean(c.pick(row, "reduceOnly", "reduce_only")),
        c.boolean(c.pick(row, "closePosition", "close_position")),
        c.text(c.pick(row, "positionSide", "position_side")),
        c.text(c.pick(row, "workingType", "working_type")),
        c.boolean(c.pick(row, "priceProtect", "price_protect")),
        c.text(c.pick(row, "origType", "orig_type")),
        c.decimal(c.pick(row, "activatePrice", "activate_price")),
        c.decimal(c.pick(row, "priceRate", "price_rate")),
        c.text(c.pick(row, "priceMatch", "price_match")),
        c.text(c.pick(row, "selfTradePreventionMode")),
        c.beijing_time(c.pick(row, "goodTillDate")),
        c.beijing_time(c.pick(row, "time")),
        c.beijing_time(c.pick(row, "updateTime")),
    )


async def upsert(cursor: Any, rows: Sequence[Mapping[str, Any]]) -> tuple[int, int]:
    """Gap-free upsert; returns ``(inserted, updated)``."""
    return await upsert_rows(
        cursor,
        table="all_orders",
        columns=COLUMNS,
        key_cols=KEY_COLS,
        rows=[to_values(row) for row in rows],
    )


async def list_recent(
    cursor: Any, symbol: str | None = None, limit: int = 20
) -> list[dict[str, Any]]:
    """Recent orders for LLM review (read-only)."""
    try:
        count = max(1, min(100, int(limit)))
    except (TypeError, ValueError):
        count = 20
    clauses: list[str] = []
    params: list[Any] = []
    if symbol and str(symbol).strip():
        clauses.append("symbol = %s")
        params.append(str(symbol).strip().upper())
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    await cursor.execute(
        "SELECT orderId, symbol, side, type, status, price, avgPrice, origQty, "
        "executedQty, time, updateTime "
        f"FROM all_orders {where} ORDER BY time DESC LIMIT %s",
        tuple(params + [count]),
    )
    return [dict(row) for row in await cursor.fetchall()]
