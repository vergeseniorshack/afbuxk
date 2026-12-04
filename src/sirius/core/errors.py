# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Frozen error-code set (additive only, never rename).

Tool rejections return ``<CODE>: detail`` strings; logs and notifications
reuse the same codes. Codes marked B2 (phase 2) are reserved placeholders.
"""

from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    """Stable machine-readable failure codes."""

    # order / risk (B2 placeholders, fail-closed when introduced)
    RISK_NO_SL = "RISK_NO_SL"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"
    LEVERAGE_LIMIT_EXCEEDED = "LEVERAGE_LIMIT_EXCEEDED"
    MARGIN_TYPE_MISMATCH = "MARGIN_TYPE_MISMATCH"
    ORDER_NOTIONAL_EXCEEDED = "ORDER_NOTIONAL_EXCEEDED"
    COOLDOWN_ACTIVE = "COOLDOWN_ACTIVE"
    # correctness (v2 active)
    REVERSE_NEEDS_CLOSE_FIRST = "REVERSE_NEEDS_CLOSE_FIRST"
    EXCHANGE_REJECTED = "EXCHANGE_REJECTED"
    BALANCE_INSUFFICIENT = "BALANCE_INSUFFICIENT"
    IDEMPOTENT_REPLAY = "IDEMPOTENT_REPLAY"
    # generic
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"


def format_error(code: ErrorCode, detail: str = "") -> str:
    """Render ``CODE`` or ``CODE: detail`` (never a bare string)."""
    text = detail.strip()
    return f"{code.value}: {text}" if text else code.value
