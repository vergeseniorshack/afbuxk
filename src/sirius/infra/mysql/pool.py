# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Async MySQL pool with per-connection ``+08:00`` timezone guarantee.

Tables use ``DATETIME(3)``; every physical connection executes
``SET time_zone='+08:00'`` once before first use (aiomysql offers no init
hook, so :meth:`MySQLPool.conn` enforces it and remembers ready connections).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any
from urllib.parse import unquote, urlsplit

import aiomysql

TIMEZONE_SQL = "SET time_zone='+08:00'"


@dataclass(frozen=True, slots=True)
class MySQLConnectionParams:
    host: str
    port: int
    user: str
    password: str = field(repr=False)
    database: str


def parse_mysql_url(url: str) -> MySQLConnectionParams:
    """Parse mysql://user:password@host:port/database without logging secrets."""
    parts = urlsplit(url.strip())
    if parts.scheme not in {"mysql", "mysql+aiomysql"}:
        raise ValueError("MYSQL_URL must use mysql:// or mysql+aiomysql://")
    if not parts.hostname or not parts.username or not parts.path.strip("/"):
        raise ValueError("MYSQL_URL must include user, host, and database")
    return MySQLConnectionParams(
        host=parts.hostname,
        port=parts.port or 3306,
        user=unquote(parts.username),
        password=unquote(parts.password or ""),
        database=parts.path.strip("/"),
    )


class MySQLPool:
    """Thin async wrapper around an aiomysql pool (timezone-safe)."""

    def __init__(self, pool: Any, *, timezone_sql: str = TIMEZONE_SQL) -> None:
        self._pool = pool
        self._timezone_sql = timezone_sql
        self._tz_ready: set[int] = set()

    @classmethod
    async def from_url(
        cls, url: str, *, min_size: int = 1, max_size: int = 5
    ) -> MySQLPool:
        params = parse_mysql_url(url)
        pool = await aiomysql.create_pool(
            host=params.host,
            port=params.port,
            user=params.user,
            password=params.password,
            db=params.database,
            minsize=min_size,
            maxsize=max_size,
            autocommit=False,
            connect_timeout=10,
        )
        return cls(pool)

    @asynccontextmanager
    async def conn(self) -> AsyncIterator[Any]:
        """Yield a connection with the session timezone already applied."""
        async with self._pool.acquire() as connection:
            if id(connection) not in self._tz_ready:
                async with connection.cursor() as cursor:
                    await cursor.execute(self._timezone_sql)
                self._tz_ready.add(id(connection))
            yield connection

    async def ping(self) -> bool:
        async with self.conn() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute("SELECT 1")
                row: object = await cursor.fetchone()
                return row == (1,)

    async def close(self) -> None:
        self._pool.close()
        await self._pool.wait_closed()

    async def __aenter__(self) -> MySQLPool:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()
