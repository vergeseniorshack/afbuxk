# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""income truth table (UK: tranId + incomeType + time)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from . import _convert as c
from ._upsert import list_all, upsert_rows

COLUMNS = (
    "symbol",
    "incomeType",
    "income",
    "asset",
    "info",
    "time",
    "tranId",
    "tradeId",
)
KEY_COLS = ("tranId", "incomeType", "time")


def to_values(row: Mapping[str, Any]) -> tuple[Any, ...]:
    tran_id = c.integer(c.pick(row, "tranId", "tran_id"))
    income_type = c.text(c.pick(row, "incomeType", "income_type"))
    moment = c.beijing_time(c.pick(row, "time", "time_ms"))
    if tran_id is None or not income_type or moment is None:
        raise ValueError("income row requires tranId, incomeType, and time")
    income = c.decimal(c.pick(row, "income"))
    if income is None:
        raise ValueError("income row requires income")
    return (
        c.text(c.pick(row, "symbol")) or "",
        income_type,
        income,
        c.text(c.pick(row, "asset")),
        c.text(c.pick(row, "info")),
        moment,
        tran_id,
        c.text(c.pick(row, "tradeId")),
    )


async def upsert(cursor: Any, rows: Sequence[Mapping[str, Any]]) -> tuple[int, int]:
    """Gap-free upsert; returns ``(inserted, updated)``."""
    return await upsert_rows(
        cursor,
        table="income",
        columns=COLUMNS,
        key_cols=KEY_COLS,
        rows=[to_values(row) for row in rows],
    )


async def list_for_fifo(
    cursor: Any, symbols: Sequence[str] | None
) -> list[dict[str, Any]]:
    """Income ordered for FIFO with ``time_ms`` normalized to millis int."""
    rows = await list_all(cursor, "income", "ORDER BY time, tranId", symbols)
    for row in rows:
        row["time_ms"] = c.millis_from_db(row.get("time"))
        row["time"] = row["time_ms"]
    return rows
