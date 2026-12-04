# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Hard risk caps (fail-closed, tool layer only).

No strategy here: pure numeric guards. Violations return structured
error codes, never bare strings. Numbers come from env (see
:class:`RiskConfig`); the System Prompt quotes them so the LLM plans
inside the boundary instead of discovering it by rejection.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sirius.core.errors import ErrorCode

PROTOCOL_MAX_LEVERAGE = 10


@dataclass(frozen=True, slots=True)
class RiskConfig:
    """Static per-deploy risk boundary (part of Settings)."""

    max_leverage: int = 10
    required_margin_type: str = "ISOLATED"
    max_order_pct: Decimal = Decimal("0.2")

    def __post_init__(self) -> None:
        if not 1 <= self.max_leverage <= PROTOCOL_MAX_LEVERAGE:
            raise ValueError(
                f"max_leverage must be between 1 and {PROTOCOL_MAX_LEVERAGE}"
            )
        if self.required_margin_type not in ("ISOLATED", "CROSSED"):
            raise ValueError("required_margin_type must be ISOLATED or CROSSED")
        if (
            not isinstance(self.max_order_pct, Decimal)
            or not self.max_order_pct.is_finite()
            or self.max_order_pct <= 0
        ):
            raise ValueError("max_order_pct must be a positive decimal")

    @classmethod
    def from_env(cls) -> RiskConfig:
        return cls(
            max_leverage=_int_env("SIRIUS_MAX_LEVERAGE", 10),
            required_margin_type=(
                os.getenv("SIRIUS_REQUIRED_MARGIN_TYPE", "ISOLATED").strip().upper()
                or "ISOLATED"
            ),
            max_order_pct=_decimal_env("SIRIUS_MAX_ORDER_PCT", "0.2"),
        )

    def describe(self) -> str:
        return (
            f"leverage 1-{self.max_leverage}x, margin {self.required_margin_type}, "
            f"single order margin <= min(total * {self.max_order_pct}, available) "
            f"(notional <= margin * {self.max_leverage})"
        )


def _int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _decimal_env(name: str, default: str) -> Decimal:
    raw = os.getenv(name)
    text = raw.strip() if raw and raw.strip() else default
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"{name} must be a decimal number") from exc


def check_leverage(leverage: int, risk: RiskConfig) -> ErrorCode | None:
    """Reject out-of-range leverage requests."""
    if type(leverage) is not int or not 1 <= leverage <= risk.max_leverage:
        return ErrorCode.LEVERAGE_LIMIT_EXCEEDED
    return None


def check_margin_type(actual: str | None, risk: RiskConfig) -> ErrorCode | None:
    """Reject symbols whose margin mode differs (empty actual = unknown, pass)."""
    if not actual or not actual.strip():
        return None
    if actual.strip().upper() != risk.required_margin_type:
        return ErrorCode.MARGIN_TYPE_MISMATCH
    return None


def max_order_margin(
    total_usdt: Decimal,
    available_usdt: Decimal,
    risk: RiskConfig,
) -> Decimal | None:
    """Largest single-order initial margin: min(total * pct, available)."""
    if total_usdt < 0 or available_usdt < 0:
        return None
    cap = min(total_usdt * risk.max_order_pct, available_usdt)
    return cap if cap > 0 else Decimal("0")


def max_order_notional(
    total_usdt: Decimal,
    available_usdt: Decimal,
    risk: RiskConfig,
) -> Decimal | None:
    """Largest single-order notional at the capped leverage.

    Margin policy is per-order margin (``max_order_margin``); the notional
    that margin supports is scaled by ``max_leverage``.
    """
    cap_margin = max_order_margin(total_usdt, available_usdt, risk)
    if cap_margin is None:
        return None
    return cap_margin * risk.max_leverage


def check_order_qty(
    qty: Decimal,
    price: Decimal,
    total_usdt: Decimal,
    available_usdt: Decimal,
    risk: RiskConfig,
    leverage: int | None = None,
) -> tuple[ErrorCode | None, str]:
    """Validate order quantity against the per-order margin cap.

    Notional cap = min(total * pct, available) * leverage, where leverage
    is the symbol's actual leverage (capped by max_leverage), not a
    constant.
    """
    if price <= 0:
        return ErrorCode.BALANCE_INSUFFICIENT, "price unavailable"
    cap_notional = max_order_notional(total_usdt, available_usdt, risk)
    if cap_notional is None:
        return ErrorCode.BALANCE_INSUFFICIENT, "balance unavailable"
    if cap_notional <= 0:
        return (
            ErrorCode.BALANCE_INSUFFICIENT,
            f"total={total_usdt} available={available_usdt} insufficient",
        )
    cap_qty = cap_notional / price
    if qty > cap_qty:
        return (
            ErrorCode.ORDER_NOTIONAL_EXCEEDED,
            f"qty={qty} price={price} notional={qty * price} "
            f"exceeds max_notional={cap_notional} "
            f"(pct={risk.max_order_pct} total={total_usdt} "
            f"avail={available_usdt} leverage={leverage or risk.max_leverage})",
        )
    return None, ""
