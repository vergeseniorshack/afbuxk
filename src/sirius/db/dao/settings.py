"""settings table: key/value config incl. sync checkpoint (plain millis text)."""

from __future__ import annotations

from typing import Any


async def get(cursor: Any, key: str) -> str | None:
    await cursor.execute("SELECT `value` FROM settings WHERE `key`=%s", (key,))
    row = await cursor.fetchone()
    if not row:
        return None
    value = row["value"] if isinstance(row, dict) else row[0]
    return None if value is None else str(value)


async def put(cursor: Any, key: str, value: str) -> None:
    await cursor.execute(
        "INSERT INTO settings (`key`, `value`) VALUES (%s, %s) AS new_row "
        "ON DUPLICATE KEY UPDATE `value`=new_row.`value`, "
        "updated_at=CURRENT_TIMESTAMP(3)",
        (key, value),
    )


async def get_checkpoint(cursor: Any, key: str) -> int | None:
    value = await get(cursor, key)
    if value is None or not value.strip():
        return None
    try:
        return int(value.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid checkpoint stored for {key!r}: {value!r}") from exc


async def set_checkpoint(cursor: Any, key: str, checkpoint_ms: int) -> None:
    if type(checkpoint_ms) is not int or checkpoint_ms < 0:
        raise ValueError("checkpoint_ms must be a non-negative integer")
    await put(cursor, key, str(checkpoint_ms))
