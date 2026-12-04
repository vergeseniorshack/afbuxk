# free signals: https://194-242-56-10.sslip.io/m/gh
"""Shared K-line cache: one big fetch per symbol/interval, sliced by callers.

``get_klines`` and the ``calc_*`` tools both read through here, so concurrent
Brain calls for the same symbol never double-hit the REST weight budget.
Freshness is TTL-based per interval; latest price always comes from
ticker/funding tools, never from this cache.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sirius.core.config import DEFAULT_KLINE_TTL_S

FetchKlines = Callable[[str, str, int], Awaitable[Sequence[Any]]]


@dataclass(frozen=True, slots=True)
class KlineData:
    """Normalized cache entry (full fetched window, callers slice tails)."""

    closes: tuple[float, ...] = ()
    volumes: tuple[float, ...] = ()
    rows: tuple[list[Any], ...] = ()


def normalize_rows(raw: Sequence[Any]) -> KlineData:
    """Normalize SDK klines (list or dict rows) into float series."""
    closes: list[float] = []
    volumes: list[float] = []
    rows: list[list[Any]] = []
    for item in raw:
        try:
            if isinstance(item, Mapping):
                close = float(item.get("close") or 0)
                volume = float(item.get("volume") or 0)
                rows.append(
                    [
                        0,
                        item.get("open"),
                        item.get("high"),
                        item.get("low"),
                        item.get("close"),
                        item.get("volume"),
                    ]
                )
            elif isinstance(item, (list, tuple)):
                close = float(item[4])
                volume = float(item[5])
                rows.append(list(item))
            else:
                continue
        except (IndexError, TypeError, ValueError):
            continue
        closes.append(close)
        volumes.append(volume)
    return KlineData(tuple(closes), tuple(volumes), tuple(rows))


@dataclass(slots=True)
class _Entry:
    data: KlineData
    fetched_at: float


class KlineCache:
    """Process-wide K-line window cache with per-key single-flight fetch."""

    def __init__(
        self,
        fetch: FetchKlines,
        *,
        ttl_s: Mapping[str, int] | None = None,
        default_ttl_s: int = 60,
        fetch_limit: int = 160,
        now: Callable[[], float] | None = None,
    ) -> None:
        if fetch_limit <= 0:
            raise ValueError("fetch_limit must be greater than zero")
        if default_ttl_s <= 0:
            raise ValueError("default_ttl_s must be greater than zero")
        merged = dict(DEFAULT_KLINE_TTL_S)
        for key, value in (ttl_s or {}).items():
            if type(value) is not int or value <= 0:
                raise ValueError(f"ttl for {key!r} must be a positive integer")
            merged[key] = value
        self._fetch = fetch
        self._ttl_s = merged
        self._default_ttl_s = default_ttl_s
        self._fetch_limit = fetch_limit
        self._now = now or time.monotonic
        self._entries: dict[tuple[str, str], _Entry] = {}
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._locks_guard = asyncio.Lock()
        self.hits = 0
        self.misses = 0

    def _ttl(self, interval: str) -> int:
        return self._ttl_s.get(interval, self._default_ttl_s)

    def _fresh(self, entry: _Entry, interval: str) -> bool:
        return self._now() - entry.fetched_at < self._ttl(interval)

    async def _key_lock(self, key: tuple[str, str]) -> asyncio.Lock:
        async with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[key] = lock
            return lock

    async def get(self, symbol: str, interval: str, need: int) -> KlineData:
        """Return cached window covering the last ``need`` points.

        Refetches (once per key under concurrency) when missing, stale,
        or shorter than ``need``.
        """
        symbol = symbol.strip().upper()
        interval = interval.strip()
        if not symbol:
            raise ValueError("symbol is required")
        if not interval:
            raise ValueError("interval is required")
        if need <= 0:
            raise ValueError("need must be greater than zero")
        key = (symbol, interval)
        entry = self._entries.get(key)
        if (
            entry is not None
            and self._fresh(entry, interval)
            and len(entry.data.closes) >= need
        ):
            self.hits += 1
            return entry.data
        lock = await self._key_lock(key)
        async with lock:
            entry = self._entries.get(key)
            if (
                entry is not None
                and self._fresh(entry, interval)
                and len(entry.data.closes) >= need
            ):
                self.hits += 1
                return entry.data
            self.misses += 1
            data = normalize_rows(
                await self._fetch(symbol, interval, max(self._fetch_limit, need + 40))
            )
            self._entries[key] = _Entry(data, self._now())
            return data

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return self.hits / total if total else 0.0
