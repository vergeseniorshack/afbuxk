# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""trade_history projection (UK: symbol + entry_trade_id + direction).

Rows are snake_case mappings produced by the FIFO builder (B2); the DAO
only persists them. Stale-segment cleanup is explicit via :func:`delete_ids`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from . import _convert as c
from ._upsert import exists_sql, insert_sql, update_sql

COLUMNS = (
    "symbol",
    "direction",
    "entry_price",
    "exit_price",
    "quantity",
    "remaining_qty",
    "entry_trade_id",
    "entry_time",
    "exit_time",
    "realized_pnl",
    "gross_realized_pnl",
    "commission",
    "funding_fee",
    "insurance_clear_fee",
    "max_qty",
    "close_status",
    "leverage",
    "roi_pct",
)
KEY_COLS = ("symbol", "entry_trade_id", "direction")

_INSERT_SQL = insert_sql("trade_history", COLUMNS)
_UPDATE_SQL = update_sql("trade_history", COLUMNS, KEY_COLS)
_SELECT_SQL = exists_sql("trade_history", KEY_COLS)


def _beijing_or_raise(value: Any, field: str) -> Any:
    moment = c.beijing_time(value)
    if moment is None:
        raise ValueError(f"history row requires {field}")
    return moment


def to_values(row: Mapping[str, Any]) -> tuple[Any, ...]:
    symbol = c.text(row.get("symbol"))
    direction = c.text(row.get("direction"))
    entry_trade_id = c.integer(row.get("entry_trade_id"))
    if not symbol or direction not in ("LONG", "SHORT") or entry_trade_id is None:
        raise ValueError("history row requires symbol/direction/entry_trade_id")
    if c.decimal(row.get("entry_price")) is None:
        raise ValueError("history row requires entry_price")
    if c.decimal(row.get("quantity")) is None:
        raise ValueError("history row requires quantity")
    if c.decimal(row.get("max_qty")) is None:
        raise ValueError("history row requires max_qty")
    close_status = c.text(row.get("close_status"))
    if close_status not in ("OPEN", "FULL"):
        raise ValueError("history row requires close_status OPEN/FULL")
    return (
        symbol,
        direction,
        c.decimal(row.get("entry_price")),
        c.decimal(row.get("exit_price")),
        c.decimal(row.get("quantity")),
        c.decimal(row.get("remaining_qty")),
        entry_trade_id,
        _beijing_or_raise(row.get("entry_time"), "entry_time"),
        c.beijing_time(row.get("exit_time")),
        c.decimal(row.get("realized_pnl")),
        c.decimal(row.get("gross_realized_pnl")),
        c.decimal(row.get("commission")),
        c.decimal(row.get("funding_fee")),
        c.decimal(row.get("insurance_clear_fee")),
        c.decimal(row.get("max_qty")),
        close_status,
        c.integer(row.get("leverage")),
        c.decimal(row.get("roi_pct")),
    )


async def upsert(cursor: Any, rows: Sequence[Mapping[str, Any]]) -> tuple[int, int]:
    """Gap-free upsert by business key; returns ``(inserted, updated)``."""
    key_idx = [COLUMNS.index(k) for k in KEY_COLS]
    non_key = [i for i in range(len(COLUMNS)) if i not in key_idx]
    inserted = 0
    updated = 0
    for row in rows:
        values = to_values(row)
        key_vals = tuple(values[i] for i in key_idx)
        await cursor.execute(_SELECT_SQL, key_vals)
        if await cursor.fetchone():
            set_vals = tuple(values[i] for i in non_key)
            await cursor.execute(_UPDATE_SQL, set_vals + key_vals)
            updated += 1
        else:
            await cursor.execute(_INSERT_SQL, values)
            inserted += 1
    return inserted, updated


async def existing_keys(
    cursor: Any, symbols: Sequence[str]
) -> dict[tuple[Any, ...], int]:
    """Map ``(symbol, entry_trade_id, direction)`` -> row id for a scope."""
    if not symbols:
        return {}
    placeholders = ", ".join(["%s"] * len(symbols))
    await cursor.execute(
        "SELECT id, symbol, entry_trade_id, direction FROM trade_history "
        f"WHERE symbol IN ({placeholders})",
        tuple(symbols),
    )
    rows = await cursor.fetchall()
    out: dict[tuple[Any, ...], int] = {}
    for row in rows:
        if isinstance(row, Mapping):
            out[(row["symbol"], row["entry_trade_id"], row["direction"])] = int(
                row["id"]
            )
        else:
            out[(row[1], row[2], row[3])] = int(row[0])
    return out


async def delete_ids(cursor: Any, ids: Sequence[int]) -> int:
    """Delete stale segments in 500-id chunks; returns deleted count."""
    ids = [i for i in ids if type(i) is int]
    deleted = 0
    for start in range(0, len(ids), 500):
        chunk = tuple(ids[start : start + 500])
        placeholders = ", ".join(["%s"] * len(chunk))
        await cursor.execute(
            f"DELETE FROM trade_history WHERE id IN ({placeholders})", chunk
        )
        deleted += int(cursor.rowcount or 0)
    return deleted


async def list_open_symbols(cursor: Any) -> set[str]:
    """Symbols with OPEN segments (for read-only reconcile)."""
    await cursor.execute(
        "SELECT DISTINCT symbol FROM trade_history WHERE close_status='OPEN'"
    )
    rows = await cursor.fetchall()
    out: set[str] = set()
    for row in rows:
        if isinstance(row, Mapping):
            out.add(str(row["symbol"]).upper())
        elif row:
            out.add(str(row[0]).upper())
    return out


async def list_recent(
    cursor: Any,
    symbol: str | None = None,
    status: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Recent FIFO segments for LLM add/exit decisions (read-only)."""
    try:
        count = max(1, min(100, int(limit)))
    except (TypeError, ValueError):
        count = 20
    clauses: list[str] = []
    params: list[Any] = []
    if symbol and str(symbol).strip():
        clauses.append("symbol = %s")
        params.append(str(symbol).strip().upper())
    if str(status or "").strip().upper() in ("OPEN", "FULL"):
        clauses.append("close_status = %s")
        params.append(str(status).strip().upper())
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    await cursor.execute(
        "SELECT symbol, direction, entry_price, exit_price, quantity, "
        "remaining_qty, entry_trade_id, entry_time, exit_time, realized_pnl, "
        "commission, funding_fee, max_qty, close_status, leverage, roi_pct "
        f"FROM trade_history {where} ORDER BY entry_time DESC LIMIT %s",
        tuple(params + [count]),
    )
    return [dict(row) for row in await cursor.fetchall()]
