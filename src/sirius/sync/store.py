# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""MySQL sync store: B1 DAOs + one transaction per ``commit_sync``.

DAO functions take cursors and never commit; this store is the only place
that commits or rolls back a sync transaction.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import aiomysql

from sirius.db import dao
from sirius.infra.mysql.pool import MySQLPool
from sirius.settlement.service import TradeHistoryRow


class MySQLSyncStore:
    """SyncStore implementation used by :class:`BinanceSyncService`."""

    def __init__(self, pool: MySQLPool) -> None:
        self._pool = pool

    async def get_checkpoint(self, key: str) -> int | None:
        async with self._pool.conn() as connection:
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                return await dao.settings.get_checkpoint(cursor, key)

    async def list_user_trades(
        self, symbols: Sequence[str] | None
    ) -> list[dict[str, Any]]:
        async with self._pool.conn() as connection:
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                return await dao.user_trades.list_for_fifo(cursor, symbols)

    async def list_income(self, symbols: Sequence[str] | None) -> list[dict[str, Any]]:
        async with self._pool.conn() as connection:
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                return await dao.income.list_for_fifo(cursor, symbols)

    async def list_trade_history(
        self,
        symbol: str | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Recent FIFO segments (read-only, for LLM add/exit decisions)."""
        async with self._pool.conn() as connection:
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                return await dao.trade_history.list_recent(
                    cursor, symbol, status, limit
                )

    async def list_order_history(
        self, symbol: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Recent orders (read-only, for LLM review)."""
        async with self._pool.conn() as connection:
            async with connection.cursor(aiomysql.DictCursor) as cursor:
                return await dao.all_orders.list_recent(cursor, symbol, limit)

    async def commit_sync(
        self,
        *,
        all_orders: Sequence[Mapping[str, Any]],
        user_trades: Sequence[Mapping[str, Any]],
        income: Sequence[Mapping[str, Any]],
        all_algo_orders: Sequence[Mapping[str, Any]],
        history: Sequence[TradeHistoryRow],
        symbols: Sequence[str],
        checkpoint_key: str,
        checkpoint_ms: int,
    ) -> dict[str, int]:
        """Persist one sync window atomically; returns per-table counts."""
        counts = {"all_orders": 0, "user_trades": 0, "income": 0}
        counts["all_algo_orders"] = 0
        async with self._pool.conn() as connection:
            try:
                async with connection.cursor() as cursor:
                    if all_orders:
                        ins, upd = await dao.all_orders.upsert(cursor, all_orders)
                        counts["all_orders"] = ins + upd
                    if user_trades:
                        ins, upd = await dao.user_trades.upsert(cursor, user_trades)
                        counts["user_trades"] = ins + upd
                    if income:
                        ins, upd = await dao.income.upsert(cursor, income)
                        counts["income"] = ins + upd
                    if all_algo_orders:
                        ins, upd = await dao.all_algo_orders.upsert(
                            cursor, all_algo_orders
                        )
                        counts["all_algo_orders"] = ins + upd
                    records = [h.to_record() for h in history]
                    if records or symbols:
                        existing = await dao.trade_history.existing_keys(
                            cursor, symbols
                        )
                        new_keys = {
                            (
                                r["symbol"],
                                r["entry_trade_id"],
                                r["direction"],
                            )
                            for r in records
                        }
                        if records:
                            await dao.trade_history.upsert(cursor, records)
                        stale = [
                            row_id
                            for key, row_id in existing.items()
                            if key not in new_keys
                        ]
                        if stale:
                            await dao.trade_history.delete_ids(cursor, stale)
                    await dao.settings.set_checkpoint(
                        cursor, checkpoint_key, checkpoint_ms
                    )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise
        return counts
