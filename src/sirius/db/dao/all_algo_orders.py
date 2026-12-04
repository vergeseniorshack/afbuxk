# free signals: https://194-242-56-10.sslip.io/m/gh
"""all_algo_orders truth table (UK: symbol + algoId)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from . import _convert as c
from ._upsert import upsert_rows

COLUMNS = (
    "algoId",
    "clientAlgoId",
    "algoType",
    "orderType",
    "symbol",
    "side",
    "positionSide",
    "timeInForce",
    "quantity",
    "algoStatus",
    "actualOrderId",
    "actualPrice",
    "triggerPrice",
    "price",
    "icebergQuantity",
    "tpTriggerPrice",
    "tpPrice",
    "slTriggerPrice",
    "slPrice",
    "tpOrderType",
    "selfTradePreventionMode",
    "workingType",
    "priceMatch",
    "closePosition",
    "priceProtect",
    "reduceOnly",
    "createTime",
    "updateTime",
    "triggerTime",
    "goodTillDate",
)
KEY_COLS = ("symbol", "algoId")


def to_values(row: Mapping[str, Any]) -> tuple[Any, ...]:
    algo_id = c.integer(c.pick(row, "algoId", "algo_id"))
    symbol = c.text(c.pick(row, "symbol"))
    if algo_id is None or not symbol:
        raise ValueError("algo order row requires algoId and symbol")
    return (
        algo_id,
        c.text(c.pick(row, "clientAlgoId", "client_algo_id")),
        c.text(c.pick(row, "algoType", "algo_type")),
        c.text(c.pick(row, "orderType", "order_type")),
        symbol,
        c.text(c.pick(row, "side")),
        c.text(c.pick(row, "positionSide")),
        c.text(c.pick(row, "timeInForce")),
        c.decimal(c.pick(row, "quantity")),
        c.text(c.pick(row, "algoStatus")),
        c.text(c.pick(row, "actualOrderId")),
        c.decimal(c.pick(row, "actualPrice")),
        c.decimal(c.pick(row, "triggerPrice")),
        c.decimal(c.pick(row, "price")),
        c.decimal(c.pick(row, "icebergQuantity")),
        c.decimal(c.pick(row, "tpTriggerPrice")),
        c.decimal(c.pick(row, "tpPrice")),
        c.decimal(c.pick(row, "slTriggerPrice")),
        c.decimal(c.pick(row, "slPrice")),
        c.text(c.pick(row, "tpOrderType")),
        c.text(c.pick(row, "selfTradePreventionMode")),
        c.text(c.pick(row, "workingType")),
        c.text(c.pick(row, "priceMatch")),
        c.boolean(c.pick(row, "closePosition")),
        c.boolean(c.pick(row, "priceProtect")),
        c.boolean(c.pick(row, "reduceOnly")),
        c.beijing_time(c.pick(row, "createTime")),
        c.beijing_time(c.pick(row, "updateTime")),
        c.beijing_time(c.pick(row, "triggerTime")),
        c.beijing_time(c.pick(row, "goodTillDate")),
    )


async def upsert(cursor: Any, rows: Sequence[Mapping[str, Any]]) -> tuple[int, int]:
    """Gap-free upsert; returns ``(inserted, updated)``."""
    return await upsert_rows(
        cursor,
        table="all_algo_orders",
        columns=COLUMNS,
        key_cols=KEY_COLS,
        rows=[to_values(row) for row in rows],
    )
