# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""user_trades truth table (UK: symbol + id)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from . import _convert as c
from ._upsert import list_all, upsert_rows

COLUMNS = (
    "buyer",
    "commission",
    "commissionAsset",
    "id",
    "maker",
    "orderId",
    "price",
    "qty",
    "quoteQty",
    "baseQty",
    "marginAsset",
    "realizedPnl",
    "side",
    "positionSide",
    "symbol",
    "pair",
    "time",
)
KEY_COLS = ("symbol", "id")


def to_values(row: Mapping[str, Any]) -> tuple[Any, ...]:
    trade_id = c.integer(c.pick(row, "id", "tradeId", "trade_id"))
    symbol = c.text(c.pick(row, "symbol"))
    if trade_id is None or not symbol:
        raise ValueError("trade row requires id and symbol")
    return (
        c.boolean(c.pick(row, "buyer")),
        c.decimal(c.pick(row, "commission")),
        c.text(c.pick(row, "commissionAsset")),
        trade_id,
        c.boolean(c.pick(row, "maker")),
        c.integer(c.pick(row, "orderId")),
        c.decimal(c.pick(row, "price")),
        c.decimal(c.pick(row, "qty")),
        c.decimal(c.pick(row, "quoteQty")),
        c.decimal(c.pick(row, "baseQty")),
        c.text(c.pick(row, "marginAsset")),
        c.decimal(c.pick(row, "realizedPnl")),
        c.text(c.pick(row, "side")),
        c.text(c.pick(row, "positionSide")),
        symbol,
        c.text(c.pick(row, "pair")),
        c.beijing_time(c.pick(row, "time")),
    )


async def upsert(cursor: Any, rows: Sequence[Mapping[str, Any]]) -> tuple[int, int]:
    """Gap-free upsert; returns ``(inserted, updated)``."""
    return await upsert_rows(
        cursor,
        table="user_trades",
        columns=COLUMNS,
        key_cols=KEY_COLS,
        rows=[to_values(row) for row in rows],
    )


async def list_for_fifo(
    cursor: Any, symbols: Sequence[str] | None
) -> list[dict[str, Any]]:
    """Trades ordered for FIFO with ``time_ms`` normalized to millis int."""
    rows = await list_all(cursor, "user_trades", "ORDER BY symbol, time, id", symbols)
    for row in rows:
        row["time_ms"] = c.millis_from_db(row.get("time"))
        row["time"] = row["time_ms"]
    return rows
