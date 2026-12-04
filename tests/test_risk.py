# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Tests for core.risk (pure guards) and Settings wiring."""

from __future__ import annotations

import os
from decimal import Decimal

import pytest

from sirius.core.config import Settings
from sirius.core.errors import ErrorCode
from sirius.core.risk import (
    RiskConfig,
    check_leverage,
    check_margin_type,
    check_order_qty,
    max_order_margin,
    max_order_notional,
)


def test_risk_defaults_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    risk = RiskConfig()
    assert (risk.max_leverage, risk.required_margin_type) == (10, "ISOLATED")
    assert risk.max_order_pct == Decimal("0.2")
    assert "1-10x" in risk.describe() and "min(total" in risk.describe()
    with pytest.raises(ValueError):
        RiskConfig(max_leverage=11)
    with pytest.raises(ValueError):
        RiskConfig(required_margin_type="MIXED")
    with pytest.raises(ValueError):
        RiskConfig(max_order_pct=Decimal("-0.1"))
    for name in list(os.environ):
        if name.startswith(("MYSQL_", "BINANCE_", "OPENAI_", "SIRIUS_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MYSQL_URL", "mysql://u:p@h/db")
    monkeypatch.setenv("BINANCE_API_KEY", "k")
    monkeypatch.setenv("BINANCE_API_SECRET", "s")
    monkeypatch.setenv("OPENAI_API_KEY", "sk")
    monkeypatch.setenv("BINANCE_SYNC_SYMBOLS", "ALL")
    monkeypatch.setenv("SIRIUS_MAX_LEVERAGE", "5")
    monkeypatch.setenv("SIRIUS_MAX_ORDER_PCT", "0.5")
    settings = Settings.from_env()
    assert settings.risk.max_leverage == 5
    assert settings.risk.max_order_pct == Decimal("0.5")
    monkeypatch.setenv("SIRIUS_MAX_LEVERAGE", "99")
    with pytest.raises(ValueError, match="max_leverage"):
        Settings.from_env()


def test_checks() -> None:
    risk = RiskConfig(
        max_leverage=5,
        required_margin_type="ISOLATED",
        max_order_pct=Decimal("0.2"),
    )
    assert check_leverage(5, risk) is None
    assert check_leverage(6, risk) is ErrorCode.LEVERAGE_LIMIT_EXCEEDED
    assert check_leverage(0, risk) is ErrorCode.LEVERAGE_LIMIT_EXCEEDED
    assert check_margin_type("ISOLATED", risk) is None
    assert check_margin_type(None, risk) is None
    assert check_margin_type("CROSSED", risk) is ErrorCode.MARGIN_TYPE_MISMATCH
    # margin cap = min(1000 * 0.2, 1000) = 200; notional = 200 * 5x = 1000
    cap = max_order_margin(Decimal("1000"), Decimal("1000"), risk)
    assert cap == Decimal("200.0")
    assert max_order_notional(Decimal("1000"), Decimal("1000"), risk) == Decimal(
        "1000.0"
    )
    assert max_order_margin(Decimal("-1"), Decimal("1000"), risk) is None
    assert max_order_notional(Decimal("-1"), Decimal("1000"), risk) is None
    code, _ = check_order_qty(
        Decimal("0.001"), Decimal("50000"), Decimal("1000"), Decimal("1000"), risk
    )
    assert code is None
    code, detail = check_order_qty(
        Decimal("1"), Decimal("50000"), Decimal("1000"), Decimal("1000"), risk
    )
    assert code is ErrorCode.ORDER_NOTIONAL_EXCEEDED and "1000" in detail
    code, _ = check_order_qty(
        Decimal("1"), Decimal("50000"), Decimal("0"), Decimal("0"), risk
    )
    assert code is ErrorCode.BALANCE_INSUFFICIENT
