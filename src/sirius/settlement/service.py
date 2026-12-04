# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Binance-style position segments and net PnL calculation."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from sirius.core import timeutil

ZERO = Decimal("0")
PNL_QUANTUM = Decimal("0.00000001")
PRICE_QUANTUM = Decimal("0.00000001")
ROI_QUANTUM = Decimal("0.0001")


@dataclass(frozen=True, slots=True)
class TradeHistoryRow:
    """One position segment and its current settlement state."""

    symbol: str
    direction: str
    entry_price: Decimal
    quantity: Decimal
    remaining_quantity: Decimal
    entry_time: datetime
    exit_time: datetime | None
    realized_pnl: Decimal
    max_qty: Decimal
    close_status: str
    exit_price: Decimal | None = None
    entry_trade_id: int = field(default=0, compare=False)
    gross_realized_pnl: Decimal = field(default=ZERO, compare=False)
    commission: Decimal = field(default=ZERO, compare=False)
    funding_fee: Decimal = field(default=ZERO, compare=False)
    insurance_clear_fee: Decimal = field(default=ZERO, compare=False)
    leverage: int | None = field(default=None, compare=False)
    roi_pct: Decimal | None = field(default=None, compare=False)

    def to_record(self) -> dict[str, Any]:
        """Snake-case DAO mapping (times as millis ints)."""
        return {
            "symbol": self.symbol,
            "direction": self.direction,
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "quantity": self.quantity,
            "remaining_qty": self.remaining_quantity,
            "entry_trade_id": self.entry_trade_id,
            "entry_time": timeutil.to_ms(
                self.entry_time.replace(tzinfo=timeutil.BEIJING)
            )
            if self.entry_time.tzinfo is None
            else timeutil.to_ms(self.entry_time),
            "exit_time": (
                timeutil.to_ms(self.exit_time.replace(tzinfo=timeutil.BEIJING))
                if self.exit_time.tzinfo is None
                else timeutil.to_ms(self.exit_time)
            )
            if self.exit_time is not None
            else None,
            "realized_pnl": self.realized_pnl,
            "gross_realized_pnl": self.gross_realized_pnl,
            "commission": self.commission,
            "funding_fee": self.funding_fee,
            "insurance_clear_fee": self.insurance_clear_fee,
            "max_qty": self.max_qty,
            "close_status": self.close_status,
            "leverage": self.leverage,
            "roi_pct": self.roi_pct,
        }


@dataclass(frozen=True, slots=True)
class _Trade:
    symbol: str
    trade_id: int
    side: str
    price: Decimal
    quantity: Decimal
    time_ms: int
    realized_pnl: Decimal
    commission: Decimal
    position_side: str


@dataclass(slots=True)
class _Lot:
    symbol: str
    direction: str
    entry_price: Decimal
    entry_time_ms: int
    entry_trade_id: int
    quantity: Decimal
    opened_quantity: Decimal
    max_qty: Decimal
    leverage: int | None
    gross_realized_pnl: Decimal = ZERO
    closed_quantity: Decimal = ZERO
    exit_notional: Decimal = ZERO
    exit_time_ms: int | None = None
    fallback_commission: Decimal = ZERO
    # trade_id -> quantity of that trade attributed to this segment
    # (open fills and close fills). A flip trade contributes to two
    # segments; trade_sizes holds its full size for pro-rata splits.
    trade_qtys: dict[int, Decimal] = field(default_factory=dict)
    trade_sizes: dict[int, Decimal] = field(default_factory=dict)


def _pick(row: Mapping[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in row:
            return row[name]
    return default


def _decimal(value: Any, field_name: str, *, default: Decimal | None = None) -> Decimal:
    if value is None or value == "":
        if default is not None:
            return default
        raise ValueError(f"Trade row requires {field_name}")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {field_name}: {value!r}") from exc
    if not result.is_finite():
        raise ValueError(f"Invalid {field_name}: {value!r}")
    return result


def _integer(value: Any, field_name: str) -> int:
    if value is None or value == "":
        raise ValueError(f"Trade row requires {field_name}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {field_name}: {value!r}") from exc


def _trade(row: Mapping[str, Any]) -> _Trade:
    symbol = str(_pick(row, "symbol", default="")).strip().upper()
    side = str(_pick(row, "side", default="")).strip().upper()
    raw_position_side = _pick(row, "positionSide", "position_side")
    position_side = (
        "BOTH"
        if raw_position_side is None or raw_position_side == ""
        else str(raw_position_side).strip().upper()
    )
    if not symbol or side not in {"BUY", "SELL"}:
        raise ValueError("Trade row requires a valid symbol and side")
    if position_side != "BOTH":
        raise ValueError("FIFO projection only supports one-way positionSide=BOTH")
    quantity = _decimal(_pick(row, "qty", "quantity"), "qty")
    if quantity <= ZERO:
        raise ValueError("Trade qty must be greater than zero")
    return _Trade(
        symbol=symbol,
        trade_id=_integer(_pick(row, "id", "tradeId", "trade_id"), "trade id"),
        side=side,
        price=_decimal(_pick(row, "price"), "price"),
        quantity=quantity,
        time_ms=_integer(_pick(row, "time", "time_ms"), "time"),
        realized_pnl=_decimal(
            _pick(row, "realizedPnl", "realized_pnl"),
            "realizedPnl",
            default=ZERO,
        ),
        commission=_decimal(_pick(row, "commission"), "commission", default=ZERO),
        position_side=position_side,
    )


def _attribute_trade(
    segment: _Lot, trade: _Trade, attributed_qty: Decimal
) -> None:
    """Record a trade's share in a segment (pro-rata for flip trades).

    A flip trade closes one segment and opens the opposite leg; its
    commission must be split by quantity instead of counted in full on
    both sides.
    """
    if attributed_qty <= ZERO or trade.quantity <= ZERO:
        return
    with localcontext() as context:
        context.prec = 80
        share = trade.commission * attributed_qty / trade.quantity
    segment.trade_qtys[trade.trade_id] = (
        segment.trade_qtys.get(trade.trade_id, ZERO) + attributed_qty
    )
    segment.trade_sizes[trade.trade_id] = trade.quantity
    segment.fallback_commission -= share


def _merge_open_segment(
    book: dict[str, _Lot | None],
    trade: _Trade,
    direction: str,
    quantity: Decimal,
    leverage: int | None,
) -> None:
    segment = book[direction]
    if segment is None:
        lot = _Lot(
            symbol=trade.symbol,
            direction=direction,
            entry_price=trade.price,
            entry_time_ms=trade.time_ms,
            entry_trade_id=trade.trade_id,
            quantity=quantity,
            opened_quantity=quantity,
            max_qty=quantity,
            leverage=leverage,
        )
        _attribute_trade(lot, trade, quantity)
        book[direction] = lot
        return

    with localcontext() as context:
        context.prec = 80
        total_quantity = segment.quantity + quantity
        segment.entry_price = (
            segment.entry_price * segment.quantity + trade.price * quantity
        ) / total_quantity
        segment.quantity = total_quantity
        segment.opened_quantity += quantity
        segment.max_qty = max(segment.max_qty, total_quantity)
        _attribute_trade(segment, trade, quantity)


def _quantize(value: Decimal, quantum: Decimal) -> Decimal:
    with localcontext() as context:
        context.prec = 80
        return value.quantize(quantum)


# Binance trade-linked income rows (COMMISSION/REALIZED_PNL) are truncated
# to whole seconds while user trades carry millis: an open-leg commission
# at 13:43:34.000 sorts before its fill at 13:43:34.199 and a strict
# [entry, exit] window silently drops it. Match commissions by trade id
# instead; the window only covers funding-style rows and orphan commissions
# whose trade id is unknown, with a small entry tolerance for the truncation.
ENTRY_TOLERANCE_MS = 5_000


def _income_trade_id(row: Mapping[str, Any]) -> int | None:
    raw = _pick(row, "tradeId", "trade_id")
    if raw is None or raw == "":
        return None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _income_values(
    segment: _Lot,
    income: Iterable[Mapping[str, Any]],
) -> tuple[Decimal, Decimal, Decimal, bool]:
    commission = ZERO
    funding_fee = ZERO
    insurance_clear_fee = ZERO
    found_commission = False
    end_ts = segment.exit_time_ms
    for row in income:
        symbol = str(_pick(row, "symbol", default="")).strip().upper()
        if symbol != segment.symbol:
            continue
        timestamp = _pick(row, "time", "time_ms")
        if timestamp is None or timestamp == "":
            continue
        timestamp_ms = int(timestamp)
        amount = _decimal(_pick(row, "income"), "income", default=ZERO)
        income_type = str(_pick(row, "incomeType", "income_type", default="")).upper()
        if income_type == "COMMISSION":
            trade_id = _income_trade_id(row)
            if trade_id is not None and trade_id in segment.trade_qtys:
                # Primary path: the commission belongs to one of this
                # segment's fills (split pro-rata for flip trades).
                full = segment.trade_sizes.get(trade_id) or ZERO
                attributed = segment.trade_qtys.get(trade_id) or ZERO
                if full > ZERO:
                    with localcontext() as context:
                        context.prec = 80
                        commission += amount * attributed / full
                    found_commission = True
                continue
            if trade_id is not None:
                # Another segment's fill (or an unknown trade): never
                # attribute by time window.
                continue
            # Orphan commission without a trade id: legacy window fallback.
            if timestamp_ms < segment.entry_time_ms - ENTRY_TOLERANCE_MS:
                continue
            if end_ts is not None and timestamp_ms > end_ts:
                continue
            commission += amount
            found_commission = True
        elif end_ts is not None and income_type == "FUNDING_FEE":
            if timestamp_ms < segment.entry_time_ms - ENTRY_TOLERANCE_MS:
                continue
            if timestamp_ms > end_ts:
                continue
            funding_fee += amount
        elif end_ts is not None and income_type == "INSURANCE_CLEAR":
            if timestamp_ms < segment.entry_time_ms - ENTRY_TOLERANCE_MS:
                continue
            if timestamp_ms > end_ts:
                continue
            insurance_clear_fee += amount
    if not found_commission:
        commission = segment.fallback_commission
    return commission, funding_fee, insurance_clear_fee, found_commission


def _beijing_datetime(timestamp_ms: int) -> datetime:
    """Millis int -> naive Beijing datetime (matches DATETIME(3) session)."""
    return timeutil.to_db(timeutil.from_ms(timestamp_ms))


def _row(
    segment: _Lot,
    income: Iterable[Mapping[str, Any]],
    *,
    has_income: bool,
) -> TradeHistoryRow:
    if has_income:
        commission, funding_fee, insurance_clear_fee, _ = _income_values(
            segment, income
        )
    else:
        commission = segment.fallback_commission
        funding_fee = ZERO
        insurance_clear_fee = ZERO
    net_profit = (
        segment.gross_realized_pnl + commission + funding_fee + insurance_clear_fee
    )
    exit_price = (
        _quantize(segment.exit_notional / segment.closed_quantity, PRICE_QUANTUM)
        if segment.closed_quantity > ZERO
        else None
    )
    entry_price = _quantize(segment.entry_price, PRICE_QUANTUM)
    initial_margin = (
        entry_price * segment.opened_quantity / segment.leverage
        if segment.leverage and segment.leverage > 0
        else entry_price * segment.opened_quantity
    )
    roi_pct = (
        _quantize(net_profit / initial_margin * 100, ROI_QUANTUM)
        if initial_margin > ZERO
        else None
    )
    is_full = segment.quantity == ZERO
    exit_ts = segment.exit_time_ms
    exit_moment = (
        _beijing_datetime(exit_ts) if is_full and exit_ts is not None else None
    )
    return TradeHistoryRow(
        symbol=segment.symbol,
        direction=segment.direction,
        entry_price=entry_price,
        quantity=segment.opened_quantity,
        remaining_quantity=segment.quantity,
        entry_time=_beijing_datetime(segment.entry_time_ms),
        exit_time=exit_moment,
        realized_pnl=_quantize(net_profit, PNL_QUANTUM),
        max_qty=segment.max_qty,
        close_status="FULL" if is_full else "OPEN",
        exit_price=exit_price,
        entry_trade_id=segment.entry_trade_id,
        gross_realized_pnl=_quantize(segment.gross_realized_pnl, PNL_QUANTUM),
        commission=_quantize(commission, PNL_QUANTUM),
        funding_fee=_quantize(funding_fee, PNL_QUANTUM),
        insurance_clear_fee=_quantize(insurance_clear_fee, PNL_QUANTUM),
        leverage=segment.leverage,
        roi_pct=roi_pct,
    )


def build_fifo_history(
    trades: Iterable[Mapping[str, Any]],
    *,
    income: Iterable[Mapping[str, Any]] | None = None,
    leverage_by_symbol: Mapping[str, int] | None = None,
) -> list[TradeHistoryRow]:
    """Rebuild Binance-style position segments from user-trade rows.

    Same-direction fills are merged into one segment, matching Binance's
    position-history presentation. Binance's realizedPnl is accumulated as-is;
    commission and settlement income are added separately for net PnL.
    """

    ordered = sorted(
        (_trade(row) for row in trades),
        key=lambda item: (item.symbol, item.time_ms, item.trade_id),
    )
    income_rows = list(income or [])
    leverage_map = {
        symbol.strip().upper(): value
        for symbol, value in (leverage_by_symbol or {}).items()
    }
    books: dict[str, dict[str, _Lot | None]] = {}
    closed: list[_Lot] = []

    for trade in ordered:
        symbol_book = books.setdefault(
            trade.symbol,
            {"LONG": None, "SHORT": None},
        )
        if trade.side == "BUY":
            close_direction, open_direction = "SHORT", "LONG"
        else:
            close_direction, open_direction = "LONG", "SHORT"

        segment = symbol_book[close_direction]
        remaining = trade.quantity
        if segment is not None:
            matched = min(remaining, segment.quantity)
            if matched > ZERO:
                with localcontext() as context:
                    context.prec = 80
                    segment.quantity -= matched
                    segment.closed_quantity += matched
                    segment.exit_notional += matched * trade.price
                    segment.gross_realized_pnl += trade.realized_pnl
                _attribute_trade(segment, trade, matched)
                segment.exit_time_ms = trade.time_ms
                remaining -= matched
                if segment.quantity == ZERO:
                    closed.append(segment)
                    symbol_book[close_direction] = None

        if remaining > ZERO:
            _merge_open_segment(
                symbol_book,
                trade,
                open_direction,
                remaining,
                leverage_map.get(trade.symbol),
            )

    open_segments = [
        segment
        for symbol_book in books.values()
        for segment in symbol_book.values()
        if segment is not None
    ]
    result = [
        _row(segment, income_rows, has_income=income is not None)
        for segment in (*closed, *open_segments)
    ]
    return sorted(
        result, key=lambda item: (item.symbol, item.entry_time, item.direction)
    )
