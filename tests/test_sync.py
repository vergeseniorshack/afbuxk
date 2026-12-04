# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Tests for settlement FIFO and sync.service (Fake exchange/store)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from sirius.core.config import SyncConfig
from sirius.db import dao
from sirius.settlement.service import build_fifo_history
from sirius.sync.service import BinanceSyncService


def _trade(
    trade_id: int,
    side: str,
    price: str,
    qty: str,
    time_ms: int,
    realized: str = "0",
    commission: str = "0",
) -> dict[str, Any]:
    return {
        "symbol": "BTCUSDT",
        "id": trade_id,
        "side": side,
        "price": price,
        "qty": qty,
        "time": time_ms,
        "realizedPnl": realized,
        "commission": commission,
        "positionSide": "BOTH",
    }


def test_fifo_open_and_full_close() -> None:
    rows = build_fifo_history(
        [_trade(1, "BUY", "100", "2", 1000), _trade(2, "SELL", "110", "2", 2000)]
    )
    assert len(rows) == 1
    lot = rows[0]
    assert lot.close_status == "FULL"
    assert lot.remaining_quantity == Decimal("0")
    assert lot.exit_price == Decimal("110.00000000")
    assert lot.entry_trade_id == 1
    assert lot.max_qty == Decimal("2")


def test_fifo_partial_close_keeps_open() -> None:
    rows = build_fifo_history(
        [
            _trade(1, "BUY", "100", "2", 1000),
            _trade(2, "SELL", "110", "1", 2000, realized="10"),
        ]
    )
    assert len(rows) == 1
    assert rows[0].close_status == "OPEN"
    assert rows[0].remaining_quantity == Decimal("1")
    assert rows[0].gross_realized_pnl == Decimal("10")


def test_fifo_reverse_opens_opposite_leg() -> None:
    rows = build_fifo_history(
        [_trade(1, "BUY", "100", "1", 1000), _trade(2, "SELL", "110", "2", 2000)]
    )
    by_direction = {r.direction: r for r in rows}
    assert by_direction["LONG"].close_status == "FULL"
    assert by_direction["SHORT"].close_status == "OPEN"
    assert by_direction["SHORT"].remaining_quantity == Decimal("1")


def test_fifo_income_adjusts_net_and_record_feeds_dao() -> None:
    income = [
        {
            "symbol": "BTCUSDT",
            "income": "-0.5",
            "incomeType": "COMMISSION",
            "time": 1500,
            "tranId": 1,
        }
    ]
    rows = build_fifo_history(
        [
            _trade(1, "BUY", "100", "1", 1000),
            _trade(2, "SELL", "110", "1", 2000, realized="10"),
        ],
        income=income,
    )
    assert rows[0].realized_pnl == Decimal("9.50000000")
    record = rows[0].to_record()
    values = dao.trade_history.to_values(record)  # must not raise
    assert len(values) == len(dao.trade_history.COLUMNS)


def test_fifo_truncated_open_commission_matched_by_trade_id() -> None:
    """Binance truncates trade-linked income to whole seconds.

    Open-leg commission at 1000 sorts before its fill at 1199; a strict
    time window drops it and the closed leg undercounts fees (prod:
    HYPE -25.12 vs -25.62, ENA -48.55 vs -49.55).
    """
    income = [
        {
            "symbol": "BTCUSDT",
            "income": "-0.4",
            "incomeType": "COMMISSION",
            "time": 1000,  # truncated, before the 1199 fill
            "tranId": 11,
            "tradeId": "1",
        },
        {
            "symbol": "BTCUSDT",
            "income": "-0.6",
            "incomeType": "COMMISSION",
            "time": 2000,
            "tranId": 12,
            "tradeId": "2",
        },
    ]
    rows = build_fifo_history(
        [
            _trade(1, "BUY", "100", "1", 1199, commission="0.4"),
            _trade(2, "SELL", "110", "1", 2000, realized="10", commission="0.6"),
        ],
        income=income,
    )
    assert len(rows) == 1
    assert rows[0].commission == Decimal("-1.00000000")
    assert rows[0].realized_pnl == Decimal("9.00000000")


def test_fifo_other_segment_commission_never_leaks_by_window() -> None:
    """A close-leg commission inside another segment's window must not leak."""
    income = [
        {
            "symbol": "BTCUSDT",
            "income": "-7",
            "incomeType": "COMMISSION",
            "time": 1500,
            "tranId": 21,
            "tradeId": "99",  # belongs to no segment here
        },
    ]
    rows = build_fifo_history(
        [
            _trade(1, "BUY", "100", "1", 1000),
            _trade(2, "SELL", "110", "1", 2000, realized="10"),
        ],
        income=income,
    )
    assert rows[0].commission == Decimal("0E-8")
    assert rows[0].realized_pnl == Decimal("10.00000000")


def test_fifo_flip_trade_splits_commission_pro_rata() -> None:
    """One fill closing 1 and opening 1 must not double-count its fee."""
    income = [
        {
            "symbol": "BTCUSDT",
            "income": "-2",
            "incomeType": "COMMISSION",
            "time": 2000,
            "tranId": 31,
            "tradeId": "2",
        },
    ]
    rows = build_fifo_history(
        [
            _trade(1, "BUY", "100", "1", 1000),
            _trade(2, "SELL", "110", "2", 2000, realized="10", commission="2"),
        ],
        income=income,
    )
    by_direction = {r.direction: r for r in rows}
    assert by_direction["LONG"].commission == Decimal("-1.00000000")
    assert by_direction["SHORT"].commission == Decimal("-1.00000000")


class FakeHistoryClient:
    def __init__(self) -> None:
        self.orders = [
            {
                "symbol": "BTCUSDT",
                "orderId": 1,
                "time": 2_000_000,
                "updateTime": 2_000_000,
            }
        ]
        self.trades = [_trade(1, "BUY", "100", "1", 2_000_000)]
        self.incomes = [
            {
                "symbol": "BTCUSDT",
                "income": "0",
                "incomeType": "COMMISSION",
                "time": 2_000_000,
                "tranId": 1,
            }
        ]

    async def all_orders(
        self, symbol: str, start: int | None, end: int | None, **kw: Any
    ) -> list[dict[str, Any]]:
        return [r for r in self.orders if _in(r.get("time"), start, end)][: kw["limit"]]

    async def user_trades(
        self, symbol: str, start: int | None, end: int | None, **kw: Any
    ) -> list[dict[str, Any]]:
        return [r for r in self.trades if _in(r.get("time"), start, end)][: kw["limit"]]

    async def income(self, start: int, end: int, **kw: Any) -> list[dict[str, Any]]:
        return [r for r in self.incomes if _in(r.get("time"), start, end)]

    async def all_algo_orders(
        self, symbol: str, start: int | None, end: int | None, **kw: Any
    ) -> list[dict[str, Any]]:
        return []

    async def leverage(self, symbol: str) -> int:
        return 5


def _in(value: Any, start: int | None, end: int | None) -> bool:
    if value is None:
        return True
    if start is not None and int(value) < start:
        return False
    if end is not None and int(value) > end:
        return False
    return True


class FakeStore:
    def __init__(self) -> None:
        self.checkpoint: int | None = None
        self.commits = 0
        self.last_history: list[Any] = []

    async def get_checkpoint(self, key: str) -> int | None:
        return self.checkpoint

    async def list_user_trades(self, symbols: Any) -> list[dict[str, Any]]:
        return []

    async def list_income(self, symbols: Any) -> list[dict[str, Any]]:
        return []

    async def commit_sync(self, **kwargs: Any) -> None:
        self.commits += 1
        self.checkpoint = kwargs["checkpoint_ms"]
        self.last_history = list(kwargs["history"])


class StoreCursor:
    def __init__(self, fail_on: int = -1) -> None:
        self.executed: list[str] = []
        self.calls = 0
        self.fail_on = fail_on

    async def __aenter__(self) -> StoreCursor:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def execute(self, sql: str, params: Any = None) -> None:
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError("db down")
        self.executed.append(sql)

    async def fetchone(self) -> Any:
        return None

    async def fetchall(self) -> list[Any]:
        return []


class StoreConn:
    def __init__(self, cursor: StoreCursor) -> None:
        self._cursor = cursor
        self.committed = False
        self.rolled_back = False

    def cursor(self, *args: Any) -> StoreCursor:
        return self._cursor

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True


class StorePool:
    def __init__(self, connection: StoreConn) -> None:
        self._connection = connection

    def conn(self) -> Any:
        connection = self._connection

        class _Ctx:
            async def __aenter__(self) -> StoreConn:
                return connection

            async def __aexit__(self, *args: object) -> None:
                return None

        return _Ctx()


@pytest.mark.asyncio
async def test_store_commit_and_rollback() -> None:
    from sirius.sync.store import MySQLSyncStore

    cursor = StoreCursor()
    pool = StorePool(StoreConn(cursor))
    store = MySQLSyncStore(pool)  # type: ignore[arg-type]
    history = build_fifo_history([_trade(1, "BUY", "100", "1", 2_000_000)])
    counts = await store.commit_sync(
        all_orders=[{"symbol": "BTCUSDT", "orderId": 1, "time": 2_000_000}],
        user_trades=[],
        income=[],
        all_algo_orders=[],
        history=history,
        symbols=["BTCUSDT"],
        checkpoint_key="ck",
        checkpoint_ms=99,
    )
    assert counts["all_orders"] == 1
    assert pool._connection.committed is True
    verbs = [s.split()[0] for s in cursor.executed]
    assert "INSERT" in verbs and "SELECT" in verbs

    bad_cursor = StoreCursor(fail_on=2)
    bad_pool = StorePool(StoreConn(bad_cursor))
    bad_store = MySQLSyncStore(bad_pool)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError):
        await bad_store.commit_sync(
            all_orders=[{"symbol": "BTCUSDT", "orderId": 1, "time": 2_000_000}],
            user_trades=[],
            income=[],
            all_algo_orders=[],
            history=[],
            symbols=[],
            checkpoint_key="ck",
            checkpoint_ms=99,
        )
    assert bad_pool._connection.rolled_back is True
    assert bad_pool._connection.committed is False


def _config(**overrides: Any) -> SyncConfig:
    base: dict[str, Any] = {
        "symbols": ("ALL",),
        "start_time_ms": None,
        "overlap_ms": 600_000,
        "page_limit": 1000,
    }
    base.update(overrides)
    return SyncConfig(**base)


@pytest.mark.asyncio
async def test_sync_first_run_falls_back_one_hour() -> None:
    store = FakeStore()
    service = BinanceSyncService(
        FakeHistoryClient(), store, _config(), now_ms=lambda: 4_600_000
    )
    summary = await service.sync_once()
    assert summary.window_start_ms == 1_000_000
    assert summary.window_end_ms == 4_600_000
    assert summary.counts["user_trades"] == 1
    assert store.checkpoint == 4_600_000
    assert len(store.last_history) == 1


@pytest.mark.asyncio
async def test_sync_rewinds_overlap_and_dedupes() -> None:
    store = FakeStore()
    store.checkpoint = 4_000_000
    service = BinanceSyncService(
        FakeHistoryClient(), store, _config(), now_ms=lambda: 4_600_000
    )
    summary = await service.sync_once()
    assert summary.window_start_ms == 3_400_000
    assert store.commits == 1


@pytest.mark.asyncio
async def test_sync_failure_keeps_checkpoint() -> None:
    class Boom(FakeHistoryClient):
        async def all_orders(self, *a: Any, **k: Any) -> Any:
            raise RuntimeError("exchange down")

    store = FakeStore()
    store.checkpoint = 4_000_000
    service = BinanceSyncService(Boom(), store, _config(), now_ms=lambda: 4_600_000)
    with pytest.raises(RuntimeError):
        await service.sync_once()
    assert store.checkpoint == 4_000_000
    assert store.commits == 0
