"""Tool runtime dependencies (built once by the composition root)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from sirius.core.risk import RiskConfig


@dataclass(slots=True)
class IdGenerator:
    """Monotonic per-process sequence for idempotency ids."""

    _next: int = 0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def next(self) -> int:
        async with self._lock:
            self._next += 1
            return self._next


@dataclass(slots=True)
class ToolDeps:
    """Everything a tool may touch: exchange, cache, ids, history ledger."""

    client: Any
    cache: Any
    ids: IdGenerator
    min_avg_trade_value_usd: float = 50.0
    risk: RiskConfig = field(default_factory=RiskConfig)
    history: Any = None
    tradfi_enabled: bool = True

    async def client_order_id(self, trace_id: str) -> str:
        """Idempotency id ``s-<trace8>-<seq>`` (Binance charset, short)."""
        seq = await self.ids.next()
        return f"s-{trace_id[:8]}-{seq}"
