"""Pool-level settings facade (Feishu binding, instance lock)."""

from __future__ import annotations

from typing import Any

from sirius.db import dao


class SettingsStore:
    """Get/set settings rows without exposing cursors to callers."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def get(self, key: str) -> str | None:
        async with self._pool.conn() as connection:
            async with connection.cursor() as cursor:
                return await dao.settings.get(cursor, key)

    async def put(self, key: str, value: str) -> None:
        async with self._pool.conn() as connection:
            try:
                async with connection.cursor() as cursor:
                    await dao.settings.put(cursor, key, value)
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise
