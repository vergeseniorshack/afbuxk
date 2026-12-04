# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Tests for core.errors / money / timeutil (100% pure-function coverage)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from sirius.core.errors import ErrorCode, format_error
from sirius.core.money import from_db as money_from_db
from sirius.core.money import to_db as money_to_db
from sirius.core.money import to_decimal
from sirius.core.timeutil import from_db as time_from_db
from sirius.core.timeutil import from_ms, to_ms
from sirius.core.timeutil import to_db as time_to_db


def test_error_codes_stable_and_formatted() -> None:
    assert ErrorCode.RISK_NO_SL.value == "RISK_NO_SL"
    assert format_error(ErrorCode.CIRCUIT_OPEN) == "CIRCUIT_OPEN"
    assert format_error(ErrorCode.VALIDATION_ERROR, " x ") == "VALIDATION_ERROR: x"


def test_to_decimal_accepts_str_int_decimal() -> None:
    assert to_decimal("61423.50") == Decimal("61423.50")
    assert to_decimal(7) == Decimal(7)
    assert to_decimal(Decimal("1.1")) == Decimal("1.1")


def test_to_decimal_rejects_float_and_garbage() -> None:
    with pytest.raises(ValueError):
        to_decimal(1.1)
    with pytest.raises(ValueError):
        to_decimal("")
    with pytest.raises(ValueError):
        to_decimal("abc")
    with pytest.raises(ValueError):
        to_decimal("NaN")


def test_money_db_roundtrip_quantizes_8dp() -> None:
    assert money_to_db(Decimal("1.123456789")) == Decimal("1.12345679")
    assert money_from_db(Decimal("2.5")) == Decimal("2.5")
    assert money_from_db("3.25") == Decimal("3.25")
    with pytest.raises(ValueError):
        money_to_db(Decimal("NaN"))


def test_ms_roundtrip_and_rejections() -> None:
    moment = datetime(2024, 9, 1, tzinfo=timezone.utc)
    assert from_ms(to_ms(moment)) == moment
    assert to_ms(moment) == 1725148800000
    with pytest.raises(ValueError):
        from_ms(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        to_ms(datetime(2024, 9, 1))


def test_db_boundary_converts_beijing() -> None:
    utc = datetime(2024, 9, 1, tzinfo=timezone.utc)
    stored = time_to_db(utc)
    assert stored.tzinfo is None
    assert (stored.hour, stored.day) == (8, 1)
    assert time_from_db(stored) == utc
    with pytest.raises(ValueError):
        time_from_db(datetime(2024, 9, 1, tzinfo=timezone.utc))
