# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Money primitives: code is Decimal, DB is DECIMAL(20, 8).

Truth tables keep the exchange verbatim numeric value; business tables keep
the normalized value. Both land in DECIMAL columns. ``float`` never enters
the money path (``to_decimal(float)`` raises).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Union

_DB_QUANTUM = Decimal("0.00000001")


def to_decimal(value: Union[str, int, Decimal]) -> Decimal:
    """Parse exchange / DB / user input into Decimal."""
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int) and not isinstance(value, bool):
        result = Decimal(value)
    elif isinstance(value, str) and value.strip() != "":
        try:
            result = Decimal(value.strip())
        except InvalidOperation as exc:
            raise ValueError(f"invalid decimal: {value!r}") from exc
    else:
        raise ValueError(f"invalid decimal: {value!r}")
    if not result.is_finite():
        raise ValueError(f"invalid decimal: {value!r}")
    return result


def to_db(value: Decimal) -> Decimal:
    """Normalize to 8dp for DECIMAL(20, 8) columns (no float involved)."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"invalid decimal: {value!r}")
    return value.quantize(_DB_QUANTUM)


def from_db(value: object) -> Decimal:
    """Read a DECIMAL column back into Decimal (aiomysql returns Decimal)."""
    if isinstance(value, Decimal):
        return value
    return to_decimal(str(value))
