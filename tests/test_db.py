# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Tests for infra.mysql.pool and db.migrate (Fake connections, no real DB)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from sirius.db.migrate import discover_migrations, migrate, split_statements
from sirius.infra.mysql.pool import MySQLPool, parse_mysql_url


class FakeCursor:
    def __init__(self, connection: FakeConnection) -> None:
        self._connection = connection

    async def __aenter__(self) -> FakeCursor:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def execute(self, sql: str, params: object = None) -> None:
        self._connection.executed.append(sql)
        key = sql.strip().upper()
        if key.startswith("SELECT VERSION"):
            self._rows = [(v,) for v in sorted(self._connection.applied)]
        elif key.startswith("SELECT 1"):
            self._rows = [(1,)]
        elif key.startswith("INSERT INTO SCHEMA_VERSION") and isinstance(params, tuple):
            self._connection.applied.add(int(params[0]))

    async def fetchall(self) -> list[tuple[int]]:
        return list(getattr(self, "_rows", []))

    async def fetchone(self) -> tuple[int] | None:
        rows = await self.fetchall()
        return rows[0] if rows else None


class FakeConnection:
    def __init__(self) -> None:
        self.executed: list[str] = []
        self.applied: set[int] = set()
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1


class FakeRawPool:
    def __init__(self, connection: FakeConnection) -> None:
        self._connection = connection
        self.closed = False

    @asynccontextmanager
    async def acquire(self) -> Any:
        yield self._connection

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


def test_parse_mysql_url() -> None:
    params = parse_mysql_url("mysql://u:p%40ss@db:3307/sirius")
    assert (params.host, params.port, params.user, params.database) == (
        "db",
        3307,
        "u",
        "sirius",
    )
    assert params.password == "p@ss"
    assert "p@ss" not in repr(params)
    with pytest.raises(ValueError, match="MYSQL_URL"):
        parse_mysql_url("postgres://u@h/db")
    with pytest.raises(ValueError, match="MYSQL_URL"):
        parse_mysql_url("mysql://h/db")


@pytest.mark.asyncio
async def test_pool_sets_timezone_once_per_connection() -> None:
    raw = FakeRawPool(FakeConnection())
    pool = MySQLPool(raw)
    async with pool.conn():
        pass
    async with pool.conn():
        pass
    tz_sets = [s for s in raw._connection.executed if "time_zone" in s]
    assert len(tz_sets) == 1
    assert await pool.ping() is True


@pytest.mark.asyncio
async def test_pool_close() -> None:
    raw = FakeRawPool(FakeConnection())
    pool = MySQLPool(raw)
    await pool.close()
    assert raw.closed is True


def test_split_statements(tmp_path: Path) -> None:
    _ = tmp_path
    sql = "CREATE TABLE a (id INT);\nCREATE TABLE b (id INT);\n"
    assert split_statements(sql) == [
        "CREATE TABLE a (id INT)",
        "CREATE TABLE b (id INT)",
    ]


def test_discover_rejects_bad_names(tmp_path: Path) -> None:
    (tmp_path / "bad.sql").write_text("SELECT 1;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="bad migration filename"):
        discover_migrations(tmp_path)
    with pytest.raises(ValueError, match="migrations dir not found"):
        discover_migrations(tmp_path / "missing")


@pytest.mark.asyncio
async def test_migrate_applies_pending_once_in_order(
    tmp_path: Path,
) -> None:
    ddl_b = "CREATE TABLE b (id INT);\n"
    ddl_a = "CREATE TABLE a (id INT);\n"
    (tmp_path / "0002_b.sql").write_text(ddl_b, encoding="utf-8")
    (tmp_path / "0001_a.sql").write_text(ddl_a, encoding="utf-8")
    pool = MySQLPool(FakeRawPool(FakeConnection()))
    assert await migrate(pool, tmp_path) == [1, 2]
    # Second run is a no-op: no new DDL, versions already recorded.
    before = len(pool._pool._connection.executed)
    assert await migrate(pool, tmp_path) == []
    rerun_ddl = [
        s
        for s in pool._pool._connection.executed[before:]
        if s.startswith("CREATE TABLE a") or s.startswith("CREATE TABLE b")
    ]
    assert rerun_ddl == []


class DirectiveCursor:
    def __init__(self, existing: set[tuple[str, str]]) -> None:
        self.executed: list[tuple[str, Any]] = []
        self.existing = existing
        self.applied: set[int] = set()

    async def __aenter__(self) -> DirectiveCursor:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append((sql, params))
        if sql.strip().upper().startswith("INSERT INTO SCHEMA_VERSION"):
            if isinstance(params, tuple):
                self.applied.add(int(params[0]))

    async def fetchone(self) -> Any:
        sql, params = self.executed[-1]
        if "information_schema" in sql and isinstance(params, tuple):
            table, column = params
            return {"n": 1 if (table, column) in self.existing else 0}
        if sql.strip().upper().startswith("SELECT VERSION"):
            rows = sorted(self.applied)
            return (rows[0],) if rows else None
        return None

    async def fetchall(self) -> list[Any]:
        return []


class DirectivePool:
    def __init__(self, cursor: DirectiveCursor) -> None:
        self._cursor = cursor

    def conn(self) -> Any:
        cursor = self._cursor

        class _Conn:
            def cursor(self, *args: Any) -> DirectiveCursor:
                return cursor

            async def commit(self) -> None:
                return None

            async def rollback(self) -> None:
                return None

        class _Ctx:
            async def __aenter__(self) -> _Conn:
                return _Conn()

            async def __aexit__(self, *args: object) -> None:
                return None

        return _Ctx()


@pytest.mark.asyncio
async def test_migrate_directives_skip_conditionally(tmp_path: Path) -> None:
    (tmp_path / "0003_x.sql").write_text(
        "-- only-if-column: t.c\nALTER TABLE t MODIFY c JSON NULL;\n"
        "-- only-if-missing-column: t.d\nALTER TABLE t ADD COLUMN d INT;\n"
        "CREATE TABLE plain (id INT);\n",
        encoding="utf-8",
    )
    # t.c exists, t.d missing -> both ALTERs run.
    cursor = DirectiveCursor({("t", "c")})
    await migrate(DirectivePool(cursor), tmp_path)
    ran = [s for s, _ in cursor.executed if s.startswith("ALTER")]
    assert len(ran) == 2
    # Opposite state -> both ALTERs skipped, plain CREATE still runs.
    cursor2 = DirectiveCursor({("t", "d")})
    await migrate(DirectivePool(cursor2), tmp_path)
    ran2 = [s for s, _ in cursor2.executed if s.startswith("ALTER")]
    assert ran2 == []
    assert any(s.startswith("CREATE TABLE plain") for s, _ in cursor2.executed)
