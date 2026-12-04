# free signals: https://194-242-56-10.sslip.io/m/gh
"""Gap-free upsert helper shared by the four truth tables.

``ON DUPLICATE KEY UPDATE`` pre-allocates AUTO_INCREMENT values on
conflicts, so sync uses select-then-insert/update instead.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def insert_sql(table: str, columns: Sequence[str]) -> str:
    names = ", ".join(columns)
    placeholders = ", ".join(["%s"] * len(columns))
    return f"INSERT INTO {table} ({names}) VALUES ({placeholders})"


def update_sql(table: str, columns: Sequence[str], key_cols: Sequence[str]) -> str:
    set_cols = [c for c in columns if c not in key_cols]
    if not set_cols:
        raise ValueError("update requires at least one non-key column")
    set_clause = ", ".join(f"{c}=%s" for c in set_cols)
    where_clause = " AND ".join(f"{k}=%s" for k in key_cols)
    return f"UPDATE {table} SET {set_clause} WHERE {where_clause}"


def exists_sql(table: str, key_cols: Sequence[str]) -> str:
    where_clause = " AND ".join(f"{k}=%s" for k in key_cols)
    return f"SELECT 1 FROM {table} WHERE {where_clause} LIMIT 1"


async def upsert_rows(
    cursor: Any,
    *,
    table: str,
    columns: Sequence[str],
    key_cols: Sequence[str],
    rows: Sequence[tuple[Any, ...]],
) -> tuple[int, int]:
    """Select-then-insert/update; returns ``(inserted, updated)`` counts."""
    insert = insert_sql(table, columns)
    select = exists_sql(table, key_cols)
    key_idx = [columns.index(k) for k in key_cols]
    non_key_idx = [i for i in range(len(columns)) if i not in key_idx]
    update = update_sql(table, columns, key_cols)
    inserted = 0
    updated = 0
    for values in rows:
        key_vals = tuple(values[i] for i in key_idx)
        await cursor.execute(select, key_vals)
        if await cursor.fetchone():
            set_vals = tuple(values[i] for i in non_key_idx)
            await cursor.execute(update, set_vals + key_vals)
            updated += 1
        else:
            await cursor.execute(insert, values)
            inserted += 1
    return inserted, updated


async def list_all(
    cursor: Any, table: str, order_by: str, symbols: Sequence[str] | None
) -> list[dict[str, Any]]:
    """Read rows ordered for FIFO; ``symbols`` empty/None means all."""
    params: tuple[str, ...] = ()
    if symbols:
        placeholders = ", ".join(["%s"] * len(symbols))
        sql = f"SELECT * FROM {table} WHERE symbol IN ({placeholders}) {order_by}"
        params = tuple(symbols)
    else:
        sql = f"SELECT * FROM {table} {order_by}"
    await cursor.execute(sql, params)
    rows = await cursor.fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        if isinstance(row, Mapping):
            out.append(dict(row))
        else:
            raise TypeError(f"{table} rows must be dicts, got {type(row)!r}")
    return out
