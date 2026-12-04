# free signals: https://194-242-56-10.sslip.io/m/gh
"""Shared row-mapping helpers for DAOs (Binance naming -> DB columns).

All exchange millis timestamps convert to naive Beijing ``DATETIME(3)``
through :mod:`sirius.core.timeutil`; amounts stay :class:`Decimal`.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any

from sirius.core import timeutil
from sirius.core.money import to_decimal


def pick(row: Mapping[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in row:
            return row[name]
    return default


def text(value: Any) -> str | None:
    return None if value is None or value == "" else str(value)


def decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return to_decimal(str(value))
    except ValueError as exc:
        raise ValueError(f"invalid decimal value: {value!r}") from exc


def integer(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"invalid integer value: {value!r}")
    try:
        return int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid integer value: {value!r}") from exc


def boolean(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        return int(value.lower() == "true")
    return int(bool(value))


def beijing_time(value: Any) -> datetime | None:
    """Millis int (or numeric str), or naive Beijing datetime passthrough."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            raise ValueError(f"invalid naive datetime: {value!r}")
        return value
    if isinstance(value, bool):
        raise ValueError(f"invalid millis value: {value!r}")
    try:
        millis = value if type(value) is int else int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid millis value: {value!r}") from exc
    if millis <= 0:
        return None
    try:
        return timeutil.to_db(timeutil.from_ms(millis))
    except ValueError as exc:
        raise ValueError(f"invalid millis value: {value!r}") from exc


def millis_from_db(value: Any) -> int | None:
    """Naive Beijing DATETIME(3) -> millis int (for FIFO inputs)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        try:
            moment = timeutil.from_db(value)
        except ValueError as exc:
            raise ValueError(f"invalid db datetime: {value!r}") from exc
        return timeutil.to_ms(moment)
    if isinstance(value, bool):
        raise ValueError(f"invalid millis value: {value!r}")
    try:
        return int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid millis value: {value!r}") from exc


def require_str(row: Mapping[str, Any], *names: str, field: str = "") -> str:
    value = text(pick(row, *names))
    if not value:
        raise ValueError(f"row requires {field or names[0]}")
    return value


def drop_none(data: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if v is not None}
