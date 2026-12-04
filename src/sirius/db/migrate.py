# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Versioned SQL migrations (idempotent, one transaction per file).

Files live in ``sql/migrations/`` as ``NNNN_name.sql``. Applied versions are
recorded in ``schema_version``. Constraint: statements are separated by a
semicolon at end of line (no semicolons inside string literals).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_FILENAME_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
_ONLY_IF_COLUMN_RE = re.compile(r"--\s*only-if-column:\s*(\w+)\.(\w+)")
_ONLY_IF_MISSING_RE = re.compile(r"--\s*only-if-missing-column:\s*(\w+)\.(\w+)")


def split_statements(sql: str) -> list[str]:
    """Split a migration file into statements on end-of-line semicolons."""
    parts = re.split(r";[ \t]*\r?\n", sql)
    return [part.strip() for part in parts if part.strip().rstrip(";").strip()]


async def _column_exists(cursor: Any, table: str, column: str) -> bool:
    await cursor.execute(
        "SELECT COUNT(*) AS n FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s AND COLUMN_NAME=%s",
        (table, column),
    )
    row = await cursor.fetchone()
    if isinstance(row, Mapping):
        return int(row["n"]) > 0
    return int(row[0]) > 0


async def _should_run(cursor: Any, statement: str) -> bool:
    """Honor `-- only-if-column` / `-- only-if-missing-column` directives."""
    match = _ONLY_IF_COLUMN_RE.search(statement)
    if match:
        return await _column_exists(cursor, match.group(1), match.group(2))
    match = _ONLY_IF_MISSING_RE.search(statement)
    if match:
        return not await _column_exists(cursor, match.group(1), match.group(2))
    return True


def discover_migrations(migrations_dir: Path) -> list[tuple[int, Path]]:
    """Return ``(version, path)`` pairs sorted by version."""
    if not migrations_dir.is_dir():
        raise ValueError(f"migrations dir not found: {migrations_dir}")
    found: list[tuple[int, Path]] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        match = _FILENAME_RE.match(path.name)
        if not match:
            raise ValueError(f"bad migration filename: {path.name}")
        found.append((int(match.group(1)), path))
    versions = [version for version, _ in found]
    if len(set(versions)) != len(versions):
        raise ValueError("duplicate migration versions")
    return found


async def _applied_versions(pool: Any) -> set[int]:
    async with pool.conn() as connection:
        async with connection.cursor() as cursor:
            await cursor.execute(
                "CREATE TABLE IF NOT EXISTS schema_version "
                "(version INT PRIMARY KEY, "
                "applied_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3))"
            )
            await cursor.execute("SELECT version FROM schema_version")
            rows = await cursor.fetchall()
        await connection.commit()
    return {int(row[0]) for row in rows}


async def migrate(pool: Any, migrations_dir: Path) -> list[int]:
    """Apply pending migrations in order; return applied versions."""
    applied = await _applied_versions(pool)
    done: list[int] = []
    for version, path in discover_migrations(migrations_dir):
        if version in applied:
            continue
        statements = split_statements(path.read_text(encoding="utf-8"))
        if not statements:
            raise ValueError(f"empty migration: {path.name}")
        async with pool.conn() as connection:
            async with connection.cursor() as cursor:
                try:
                    for statement in statements:
                        if not await _should_run(cursor, statement):
                            continue
                        await cursor.execute(_strip_directives(statement))
                    await cursor.execute(
                        "INSERT INTO schema_version (version) VALUES (%s)",
                        (version,),
                    )
                except Exception:
                    await connection.rollback()
                    raise
                await connection.commit()
        done.append(version)
    return done


def _strip_directives(statement: str) -> str:
    """Remove directive comment lines before sending SQL to MySQL."""
    kept = [
        line
        for line in statement.splitlines()
        if not line.strip().startswith("-- only-if-")
    ]
    return "\n".join(kept)
