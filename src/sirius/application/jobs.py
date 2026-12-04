# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Fixed business tasks: scan the market, manage positions and orders."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from sirius.brain import BrainLoop, BrainResult
from sirius.tools import ToolContext, ToolResult, execute

logger = logging.getLogger(__name__)

TASKS = frozenset({"scan", "manage_position", "manage_order"})


@dataclass(frozen=True, slots=True)
class ManagementResult:
    symbols: tuple[str, ...]
    results: tuple[BrainResult, ...]
    errors: tuple[str, ...] = ()


class BusinessTaskRunner:
    """Dispatch fixed business tasks (no JSON decision payloads)."""

    def __init__(
        self,
        brain: BrainLoop,
        deps: Any,
        *,
        max_parallel_symbols: int = 4,
    ) -> None:
        if max_parallel_symbols <= 0:
            raise ValueError("max_parallel_symbols must be greater than zero")
        self._brain = brain
        self._deps = deps
        self._max_parallel_symbols = max_parallel_symbols

    async def run(
        self,
        task: str,
        *,
        symbol: str | None = None,
        prompt: str | None = None,
    ) -> BrainResult | ManagementResult:
        task_name = task.strip().lower()
        if task_name not in TASKS:
            raise ValueError(f"unsupported business task: {task}")
        logger.info("business start task=%s symbol=%s", task_name, symbol or "-")
        if task_name in {"manage_position", "manage_order"} and symbol is None:
            return await self._manage_symbols(task_name, prompt)
        result = await self._brain.run(task_name, symbol=symbol, prompt=prompt)
        logger.info(
            "business done task=%s symbol=%s steps=%s tools=%s",
            task_name,
            symbol or "-",
            result.steps,
            len(result.tool_results),
        )
        return result

    async def _manage_symbols(
        self, task_name: str, prompt: str | None
    ) -> ManagementResult:
        ctx = ToolContext(trace_id=uuid4().hex, deps=self._deps)
        if task_name == "manage_position":
            probed: ToolResult = await execute("get_position", {}, ctx)
        else:
            probed = await execute("get_open_orders", {}, ctx)
        errors = () if probed.success else (probed.error or "probe failed",)
        symbols = sorted(_symbols_from_result(probed))
        logger.info("manage %s symbols=%s errors=%s", task_name, symbols, errors)
        semaphore = asyncio.Semaphore(self._max_parallel_symbols)

        async def manage_symbol(symbol: str) -> BrainResult:
            async with semaphore:
                return await self._brain.run(task_name, symbol=symbol, prompt=prompt)

        managed = await asyncio.gather(
            *(manage_symbol(symbol) for symbol in symbols), return_exceptions=True
        )
        results: list[BrainResult] = []
        error_list = list(errors)
        for symbol, outcome in zip(symbols, managed, strict=True):
            if isinstance(outcome, BaseException):
                error_list.append(f"{symbol}: {outcome}")
            else:
                results.append(outcome)
        return ManagementResult(tuple(symbols), tuple(results), tuple(error_list))


def _symbols_from_result(result: ToolResult) -> set[str]:
    if not result.success:
        return set()
    data = result.value()
    rows = data if isinstance(data, list) else [data]
    return {
        str(row["symbol"]).strip().upper()
        for row in rows
        if isinstance(row, Mapping) and isinstance(row.get("symbol"), str)
    }
