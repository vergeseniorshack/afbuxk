# free signals: https://194-242-56-10.sslip.io/m/gh
"""Windowed synchronization of Binance history resources."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from sirius.core.config import SyncConfig
from sirius.settlement.service import TradeHistoryRow, build_fifo_history

TEN_MINUTES_MS = 10 * 60 * 1000
MAX_API_WINDOW_MS = 6 * 24 * 60 * 60 * 1000
FIRST_RUN_FALLBACK_MS = 3600 * 1000

TimePageFetch = Callable[[int, int, int], Awaitable[list[dict[str, Any]]]]
IdPageFetch = Callable[[int, int], Awaitable[list[dict[str, Any]]]]


@dataclass(frozen=True, slots=True)
class SyncSummary:
    window_start_ms: int
    window_end_ms: int
    counts: Mapping[str, int]


class BinanceHistoryClient(Protocol):
    async def all_orders(
        self,
        symbol: str,
        start_time: int | None = None,
        end_time: int | None = None,
        *,
        order_id: int | None = None,
        limit: int,
    ) -> list[dict[str, Any]]: ...

    async def user_trades(
        self,
        symbol: str,
        start_time: int | None = None,
        end_time: int | None = None,
        *,
        from_id: int | None = None,
        limit: int,
    ) -> list[dict[str, Any]]: ...

    async def income(
        self,
        start_time: int,
        end_time: int,
        *,
        symbol: str | None,
        page: int,
        limit: int,
    ) -> list[dict[str, Any]]: ...

    async def all_algo_orders(
        self,
        symbol: str,
        start_time: int | None = None,
        end_time: int | None = None,
        *,
        algo_id: int | None = None,
        limit: int,
    ) -> list[dict[str, Any]]: ...

    async def leverage(self, symbol: str) -> int: ...


class SyncStore(Protocol):
    async def get_checkpoint(self, key: str) -> int | None: ...

    async def list_user_trades(
        self, symbols: Sequence[str] | None
    ) -> list[dict[str, Any]]: ...

    async def list_income(
        self, symbols: Sequence[str] | None
    ) -> list[dict[str, Any]]: ...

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
    ) -> dict[str, int]: ...


def _system_now_ms() -> int:
    return time.time_ns() // 1_000_000


def _row_id(kind: str, row: Mapping[str, Any]) -> tuple[Any, ...]:
    if kind == "all_orders":
        return (row.get("symbol"), row.get("orderId", row.get("order_id")))
    if kind == "user_trades":
        return (
            row.get("symbol"),
            row.get("id", row.get("tradeId", row.get("trade_id"))),
        )
    if kind == "income":
        return (
            row.get("tranId", row.get("tran_id")),
            row.get("symbol", ""),
            row.get("incomeType", row.get("income_type")),
            row.get("time", row.get("time_ms")),
        )
    return (row.get("symbol"), row.get("algoId", row.get("algo_id")))


def _row_symbol(row: Mapping[str, Any]) -> str | None:
    value = row.get("symbol")
    return value.strip().upper() if isinstance(value, str) and value.strip() else None


def _dedupe(kind: str, rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        unique[_row_id(kind, row)] = dict(row)
    return list(unique.values())


def _row_time(kind: str, row: Mapping[str, Any]) -> int | None:
    names = {
        "all_orders": ("time", "time_ms", "updateTime", "update_time_ms"),
        "user_trades": ("time", "time_ms"),
        "income": ("time", "time_ms"),
        "all_algo_orders": (
            "createTime",
            "create_time_ms",
            "updateTime",
            "update_time_ms",
            "triggerTime",
            "trigger_time_ms",
        ),
    }[kind]
    for name in names:
        value = row.get(name)
        if value is not None and value != "":
            return int(value)
    return None


def _row_cursor_id(kind: str, row: Mapping[str, Any]) -> int | None:
    names = {
        "all_orders": ("orderId", "order_id"),
        "user_trades": ("id", "tradeId", "trade_id"),
        "all_algo_orders": ("algoId", "algo_id"),
    }[kind]
    for name in names:
        value = row.get(name)
        if value is not None and value != "":
            return int(value)
    return None


def _in_window(kind: str, row: Mapping[str, Any], start: int, end: int) -> bool:
    timestamp = _row_time(kind, row)
    return timestamp is None or start <= timestamp <= end


async def _fetch_time_pages(
    kind: str,
    fetch_by_time: TimePageFetch,
    fetch_by_id: IdPageFetch,
    start: int,
    end: int,
    limit: int,
) -> list[dict[str, Any]]:
    cursor = start
    result: list[Mapping[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    id_cursor: int | None = None
    while cursor <= end or id_cursor is not None:
        page = (
            await fetch_by_time(cursor, end, limit)
            if id_cursor is None
            else await fetch_by_id(id_cursor, limit)
        )
        for row in page:
            if _in_window(kind, row, start, end):
                identity = _row_id(kind, row)
                if identity not in seen:
                    result.append(row)
                    seen.add(identity)
        if len(page) < limit:
            break
        if id_cursor is not None and any(
            (timestamp := _row_time(kind, row)) is not None and timestamp > end
            for row in page
        ):
            break
        ids = [
            cursor_id
            for row in page
            if (cursor_id := _row_cursor_id(kind, row)) is not None
        ]
        if not ids:
            raise RuntimeError(f"Cannot paginate {kind}: response has no ID")
        next_id = max(ids) + 1
        if id_cursor is not None and next_id <= id_cursor:
            raise RuntimeError(f"Cannot paginate {kind}: ID cursor made no progress")
        id_cursor = next_id
    return _dedupe(kind, result)


async def _fetch_income_pages(
    client: BinanceHistoryClient,
    start: int,
    end: int,
    limit: int,
) -> list[dict[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    page = 1
    while True:
        batch = await client.income(
            start,
            end,
            symbol=None,
            page=page,
            limit=limit,
        )
        rows.extend(row for row in batch if _in_window("income", row, start, end))
        if len(batch) < limit:
            break
        page += 1
        if page > 10_000:
            raise RuntimeError("Cannot paginate income: page limit exceeded")
    return _dedupe("income", rows)


def _windows(start: int, end: int) -> Iterable[tuple[int, int]]:
    cursor = start
    while cursor <= end:
        window_end = min(end, cursor + MAX_API_WINDOW_MS - 1)
        yield cursor, window_end
        cursor = window_end + 1


class BinanceSyncService:
    """Fetch, project, and atomically checkpoint Binance account history."""

    def __init__(
        self,
        client: BinanceHistoryClient,
        store: SyncStore,
        config: SyncConfig,
        *,
        checkpoint_key: str = "sync_checkpoint",
        now_ms: Callable[[], int] | None = None,
    ) -> None:
        if not checkpoint_key.strip():
            raise ValueError("checkpoint_key is required")
        self._client = client
        self._store = store
        self.config = config
        self._checkpoint_key = checkpoint_key
        self._now_ms = now_ms or _system_now_ms

    async def sync_once(self) -> SyncSummary:
        account_wide = self.config.symbols == ("ALL",)
        symbols = () if account_wide else self.config.symbols
        if not account_wide and not symbols:
            raise ValueError("BINANCE_SYNC_SYMBOLS must contain at least one symbol")

        checkpoint = await self._store.get_checkpoint(self._checkpoint_key)
        if checkpoint is None:
            # First run: explicit START_TIME wins, otherwise fall back 1h.
            window_start = self.config.start_time_ms
            if window_start is None:
                window_start = self._now_ms() - FIRST_RUN_FALLBACK_MS
        else:
            window_start = max(0, checkpoint - self.config.overlap_ms)
        window_end = self._now_ms()
        if window_start > window_end:
            raise ValueError("Synchronization start time is in the future")

        all_orders: list[Mapping[str, Any]] = []
        user_trades: list[Mapping[str, Any]] = []
        income: list[Mapping[str, Any]] = []
        all_algo_orders: list[Mapping[str, Any]] = []

        for chunk_start, chunk_end in _windows(window_start, window_end):
            if account_wide:

                async def orders_by_time(
                    start: int, end: int, limit: int
                ) -> list[dict[str, Any]]:
                    return await self._client.all_orders("", start, end, limit=limit)

                async def orders_by_id(
                    order_id: int, limit: int
                ) -> list[dict[str, Any]]:
                    return await self._client.all_orders(
                        "", order_id=order_id, limit=limit
                    )

                all_orders.extend(
                    await _fetch_time_pages(
                        "all_orders",
                        orders_by_time,
                        orders_by_id,
                        chunk_start,
                        chunk_end,
                        self.config.page_limit,
                    )
                )

                async def trades_by_time(
                    start: int, end: int, limit: int
                ) -> list[dict[str, Any]]:
                    return await self._client.user_trades("", start, end, limit=limit)

                async def trades_by_id(
                    from_id: int, limit: int
                ) -> list[dict[str, Any]]:
                    return await self._client.user_trades(
                        "", from_id=from_id, limit=limit
                    )

                user_trades.extend(
                    await _fetch_time_pages(
                        "user_trades",
                        trades_by_time,
                        trades_by_id,
                        chunk_start,
                        chunk_end,
                        self.config.page_limit,
                    )
                )
            else:
                for symbol in symbols:

                    async def sym_orders_time(
                        start: int, end: int, limit: int, symbol: str = symbol
                    ) -> list[dict[str, Any]]:
                        return await self._client.all_orders(
                            symbol, start, end, limit=limit
                        )

                    async def sym_orders_id(
                        order_id: int, limit: int, symbol: str = symbol
                    ) -> list[dict[str, Any]]:
                        return await self._client.all_orders(
                            symbol, order_id=order_id, limit=limit
                        )

                    all_orders.extend(
                        await _fetch_time_pages(
                            "all_orders",
                            sym_orders_time,
                            sym_orders_id,
                            chunk_start,
                            chunk_end,
                            self.config.page_limit,
                        )
                    )

                    async def sym_trades_time(
                        start: int, end: int, limit: int, symbol: str = symbol
                    ) -> list[dict[str, Any]]:
                        return await self._client.user_trades(
                            symbol, start, end, limit=limit
                        )

                    async def sym_trades_id(
                        from_id: int, limit: int, symbol: str = symbol
                    ) -> list[dict[str, Any]]:
                        return await self._client.user_trades(
                            symbol, from_id=from_id, limit=limit
                        )

                    user_trades.extend(
                        await _fetch_time_pages(
                            "user_trades",
                            sym_trades_time,
                            sym_trades_id,
                            chunk_start,
                            chunk_end,
                            self.config.page_limit,
                        )
                    )
            income.extend(
                await _fetch_income_pages(
                    self._client,
                    chunk_start,
                    chunk_end,
                    self.config.page_limit,
                )
            )

        algo_symbols = set(symbols)
        if account_wide:
            algo_symbols.update(
                found
                for row in (*all_orders, *user_trades)
                if (found := _row_symbol(row)) is not None
            )
        for chunk_start, chunk_end in _windows(window_start, window_end):
            for symbol in sorted(algo_symbols):

                async def algo_by_time(
                    start: int, end: int, limit: int, symbol: str = symbol
                ) -> list[dict[str, Any]]:
                    return await self._client.all_algo_orders(
                        symbol, start, end, limit=limit
                    )

                async def algo_by_id(
                    algo_id: int, limit: int, symbol: str = symbol
                ) -> list[dict[str, Any]]:
                    return await self._client.all_algo_orders(
                        symbol, algo_id=algo_id, limit=limit
                    )

                all_algo_orders.extend(
                    await _fetch_time_pages(
                        "all_algo_orders",
                        algo_by_time,
                        algo_by_id,
                        chunk_start,
                        chunk_end,
                        self.config.page_limit,
                    )
                )

        unique_orders = _dedupe("all_orders", all_orders)
        unique_trades = _dedupe("user_trades", user_trades)
        unique_income = _dedupe("income", income)
        unique_algo_orders = _dedupe("all_algo_orders", all_algo_orders)

        history_scope: Sequence[str] | None = None if account_wide else symbols
        existing_trades = await self._store.list_user_trades(history_scope)
        existing_income = await self._store.list_income(history_scope)
        history_trades = _dedupe(
            "user_trades",
            [*existing_trades, *unique_trades],
        )
        history_income = _dedupe(
            "income",
            [*existing_income, *unique_income],
        )
        history_symbols = (
            sorted(
                {
                    found
                    for row in history_trades
                    if (found := _row_symbol(row)) is not None
                }
            )
            if account_wide
            else list(symbols)
        )
        leverage_by_symbol = {
            symbol: await self._client.leverage(symbol) for symbol in history_symbols
        }
        history = build_fifo_history(
            history_trades,
            income=history_income,
            leverage_by_symbol=leverage_by_symbol,
        )

        await self._store.commit_sync(
            all_orders=unique_orders,
            user_trades=unique_trades,
            income=unique_income,
            all_algo_orders=unique_algo_orders,
            history=history,
            symbols=history_symbols,
            checkpoint_key=self._checkpoint_key,
            checkpoint_ms=window_end,
        )
        return SyncSummary(
            window_start_ms=window_start,
            window_end_ms=window_end,
            counts={
                "all_orders": len(unique_orders),
                "user_trades": len(unique_trades),
                "income": len(unique_income),
                "all_algo_orders": len(unique_algo_orders),
            },
        )
