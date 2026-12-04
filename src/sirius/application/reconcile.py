# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Read-only reconcile: exchange state vs OPEN projection (warn, never write)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sirius.db import dao

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    position_symbols: tuple[str, ...]
    open_order_symbols: tuple[str, ...]
    open_segment_symbols: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    balance_usdt: str | None = None


def _position_symbols(positions: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(positions, list):
        for row in positions:
            if isinstance(row, Mapping) and isinstance(row.get("symbol"), str):
                out.add(str(row["symbol"]).upper())
    return out


async def reconcile(client: Any, pool: Any) -> ReconcileReport:
    """Snapshot exchange state and diff against OPEN segments (read-only)."""
    warnings: list[str] = []
    try:
        positions = await client.get_position()
        orders = await client.get_open_orders()
        balance_rows = await client.get_balance("USDT")
    except Exception as exc:
        warning = f"reconcile fetch failed: {exc}"
        logger.warning(warning)
        return ReconcileReport((), (), (), (warning,))
    position_symbols = _position_symbols(positions)
    order_symbols = _position_symbols(orders)
    balance_usdt: str | None = None
    if isinstance(balance_rows, list):
        for row in balance_rows:
            if isinstance(row, Mapping):
                for key in ("availableBalance", "balance", "walletBalance"):
                    value = row.get(key)
                    if value is not None and str(value).strip() != "":
                        balance_usdt = str(value)
                        break
    try:
        async with pool.conn() as connection:
            async with connection.cursor() as cursor:
                open_symbols = await dao.trade_history.list_open_symbols(cursor)
    except Exception as exc:
        warning = f"reconcile local read failed: {exc}"
        logger.warning(warning)
        return ReconcileReport(
            tuple(sorted(position_symbols)),
            tuple(sorted(order_symbols)),
            (),
            (warning,),
            balance_usdt,
        )
    for symbol in sorted(position_symbols - open_symbols):
        warnings.append(f"{symbol}: exchange position without OPEN segment")
    for symbol in sorted(open_symbols - position_symbols):
        warnings.append(f"{symbol}: OPEN segment without exchange position")
    for warning in warnings:
        logger.warning("reconcile mismatch: %s", warning)
    return ReconcileReport(
        tuple(sorted(position_symbols)),
        tuple(sorted(order_symbols)),
        tuple(sorted(open_symbols)),
        tuple(warnings),
        balance_usdt,
    )
