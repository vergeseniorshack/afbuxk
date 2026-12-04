# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Time primitives: business side is UTC, DAO boundary converts.

MySQL session runs ``+08:00`` and tables use ``DATETIME(3)``; the DAO layer
converts at the boundary via :func:`to_db` / :func:`from_db`. Exchange
millis ints convert via :func:`from_ms` / :func:`to_ms`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

_BEIJING = timezone(timedelta(hours=8))

#: Beijing session timezone (naive DATETIME(3) values are wall time here).
BEIJING = _BEIJING


def now_ms() -> int:
    """Current UTC time as exchange-style millis int."""
    return to_ms(datetime.now(timezone.utc))


def from_ms(value: int) -> datetime:
    """Exchange millis int -> aware UTC datetime."""
    if type(value) is not int:
        raise ValueError(f"millis must be an integer: {value!r}")
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc)


def to_ms(moment: datetime) -> int:
    """Aware datetime -> exchange millis int (naive input rejected)."""
    if moment.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    return int(moment.timestamp() * 1000)


def to_db(moment: datetime) -> datetime:
    """Aware UTC datetime -> naive Beijing datetime for DATETIME(3)."""
    if moment.tzinfo is None:
        raise ValueError("datetime must be timezone-aware")
    return moment.astimezone(_BEIJING).replace(tzinfo=None)


def from_db(value: datetime) -> datetime:
    """Naive Beijing DATETIME(3) -> aware UTC datetime."""
    if not isinstance(value, datetime) or value.tzinfo is not None:
        raise ValueError(f"DB datetime must be naive: {value!r}")
    return value.replace(tzinfo=_BEIJING).astimezone(timezone.utc)
