"""Tests for db.dao (Fake cursor, no MySQL)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from sirius.db import dao
from sirius.db.migrate import discover_migrations


class FakeCursor:
    def __init__(
        self,
        fetchone_queue: list[Any] | None = None,
        fetchall_rows: list[Any] | None = None,
        rowcount: int = 0,
        lastrowid: int | None = None,
    ) -> None:
        self.executed: list[tuple[str, Any]] = []
        self._one = list(fetchone_queue or [])
        self._all = fetchall_rows or []
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    async def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append((sql, params))

    async def fetchone(self) -> Any:
        return self._one.pop(0) if self._one else None

    async def fetchall(self) -> list[Any]:
        return list(self._all)

    def verbs(self) -> list[str]:
        return [sql.split()[0].upper() for sql, _ in self.executed]


@pytest.mark.asyncio
async def test_settings_roundtrip_and_checkpoint() -> None:
    cur = FakeCursor(fetchone_queue=[{"value": "v"}])
    assert await dao.settings.get(cur, "k") == "v"
    assert await dao.settings.get(FakeCursor(), "k") is None
    cur = FakeCursor()
    await dao.settings.put(cur, "k", "v")
    assert cur.verbs() == ["INSERT"]
    assert (
        await dao.settings.get_checkpoint(
            FakeCursor(fetchone_queue=[{"value": "123"}]), "ck"
        )
        == 123
    )
    with pytest.raises(ValueError, match="checkpoint"):
        await dao.settings.get_checkpoint(
            FakeCursor(fetchone_queue=[{"value": "oops"}]), "ck"
        )
    with pytest.raises(ValueError):
        await dao.settings.set_checkpoint(FakeCursor(), "ck", -1)


@pytest.mark.asyncio
async def test_orders_upsert_insert_then_update() -> None:
    row = {"orderId": 7, "symbol": "BTCUSDT", "price": "100.5", "time": 1725148800000}
    cur = FakeCursor(fetchone_queue=[None, (1,)])
    assert await dao.all_orders.upsert(cur, [row, row]) == (1, 1)
    assert cur.verbs() == ["SELECT", "INSERT", "SELECT", "UPDATE"]
    with pytest.raises(ValueError, match="orderId"):
        dao.all_orders.to_values({"symbol": "BTCUSDT"})


@pytest.mark.asyncio
async def test_truth_tables_validate_and_empty() -> None:
    cur = FakeCursor()
    assert await dao.user_trades.upsert(cur, []) == (0, 0)
    assert await dao.income.upsert(cur, []) == (0, 0)
    assert await dao.all_algo_orders.upsert(cur, []) == (0, 0)
    with pytest.raises(ValueError, match="trade row"):
        dao.user_trades.to_values({"id": 1})
    with pytest.raises(ValueError, match="income row"):
        dao.income.to_values({"tranId": 1})
    with pytest.raises(ValueError, match="algoId"):
        dao.all_algo_orders.to_values({"symbol": "BTCUSDT"})


@pytest.mark.asyncio
async def test_list_for_fifo_normalizes_millis() -> None:
    moment = datetime(2024, 9, 1, 8, 0, 0)  # Beijing noon-midnight -> UTC midnight
    cur = FakeCursor(fetchall_rows=[{"symbol": "BTCUSDT", "time": moment}])
    rows = await dao.user_trades.list_for_fifo(cur, ["BTCUSDT"])
    assert rows[0]["time_ms"] == 1725148800000
    assert "symbol IN" in cur.executed[0][0]
    cur2 = FakeCursor(fetchall_rows=[{"symbol": "", "time": moment}])
    rows2 = await dao.income.list_for_fifo(cur2, None)
    assert rows2[0]["time"] == 1725148800000
    assert "WHERE" not in cur2.executed[0][0].upper().split("ORDER")[0]


def _history_row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "symbol": "BTCUSDT",
        "direction": "LONG",
        "entry_price": Decimal("100"),
        "quantity": Decimal("1"),
        "remaining_qty": Decimal("1"),
        "entry_trade_id": 9,
        "entry_time": 1725148800000,
        "realized_pnl": Decimal("0"),
        "gross_realized_pnl": Decimal("0"),
        "commission": Decimal("0"),
        "funding_fee": Decimal("0"),
        "insurance_clear_fee": Decimal("0"),
        "max_qty": Decimal("1"),
        "close_status": "OPEN",
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
async def test_history_upsert_keys_and_delete() -> None:
    cur = FakeCursor(fetchone_queue=[None, (1,)])
    rows = [_history_row(), _history_row()]
    assert await dao.trade_history.upsert(cur, rows) == (1, 1)
    with pytest.raises(ValueError, match="direction"):
        dao.trade_history.to_values(_history_row(direction="SIDEWAYS"))
    with pytest.raises(ValueError, match="close_status"):
        dao.trade_history.to_values(_history_row(close_status="HALF"))
    cur2 = FakeCursor(
        fetchall_rows=[
            {"symbol": "BTCUSDT", "entry_trade_id": 9, "direction": "LONG", "id": 3},
            (4, "ETHUSDT", 10, "SHORT"),
        ],
        rowcount=1,
    )
    keys = await dao.trade_history.existing_keys(cur2, ["BTCUSDT"])
    assert keys == {("BTCUSDT", 9, "LONG"): 3, ("ETHUSDT", 10, "SHORT"): 4}
    assert await dao.trade_history.existing_keys(cur2, []) == {}
    cur3 = FakeCursor(rowcount=500)
    assert await dao.trade_history.delete_ids(cur3, list(range(1, 502))) == 1000
    deletes = [s for s, _ in cur3.executed if s.startswith("DELETE")]
    assert len(deletes) == 2


def test_migration_discovers_v1() -> None:
    versions = [v for v, _ in discover_migrations(Path("sql/migrations"))]
    assert versions == [1, 2, 3, 4]
