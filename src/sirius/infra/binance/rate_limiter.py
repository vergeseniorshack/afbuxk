# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Token-bucket rate limiter with server-truth calibration.

Local budget guards Binance IP weight (default 6000/min for Futures).
After each call the client feeds back ``X-MBX-USED-WEIGHT`` when available;
server usage wins over the local estimate (fail-safe: assume we spent more).
"""

from __future__ import annotations

import asyncio
import time


class RateLimiter:
    """Asyncio token bucket (single instance, shared by one REST client)."""

    def __init__(
        self, *, capacity: float = 6000.0, refill_per_second: float = 100.0
    ) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be greater than zero")
        if refill_per_second <= 0:
            raise ValueError("refill_per_second must be greater than zero")
        self._capacity = capacity
        self._refill_per_second = refill_per_second
        self._tokens = capacity
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    @property
    def capacity(self) -> float:
        return self._capacity

    def _refill(self, now: float) -> None:
        elapsed = now - self._updated
        if elapsed > 0:
            self._tokens = min(
                self._capacity, self._tokens + elapsed * self._refill_per_second
            )
            self._updated = now

    async def acquire(self, weight: float = 1.0) -> None:
        """Wait until ``weight`` budget is available, then consume it."""
        if weight <= 0:
            raise ValueError("weight must be greater than zero")
        if weight > self._capacity:
            raise ValueError("weight exceeds limiter capacity")
        async with self._lock:
            while True:
                self._refill(time.monotonic())
                if self._tokens >= weight:
                    self._tokens -= weight
                    return
                deficit = weight - self._tokens
                await asyncio.sleep(deficit / self._refill_per_second)

    def calibrate(self, used_weight: int | None) -> None:
        """Adopt server-side usage when it exceeds the local estimate."""
        if used_weight is None or used_weight < 0:
            return
        spent_local = self._capacity - self._tokens
        if used_weight > spent_local:
            self._tokens = max(0.0, self._capacity - used_weight)

    def available(self) -> float:
        """Current local budget (tests / observability)."""
        self._refill(time.monotonic())
        return self._tokens
