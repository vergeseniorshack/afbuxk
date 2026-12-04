"""Trade tools: hard risk caps enforced here (fail-closed).

v2 active guards: leverage cap, required margin mode, single-order
notional caps (position-pct + USDT ceiling), plus an automatic
whole-position STOP (entry reversed by 2x ATR) armed after every opening
fill that lacks one. Circuit breakers and Guardian arrive in phase 2.
Kept correctness semantics: position-side/reduce_only derivation from
live positions, idempotency ids on every write, and the -4130
closePosition hint.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from sirius.core.errors import ErrorCode, format_error
from sirius.core.risk import (
    RiskConfig,
    check_leverage,
    check_margin_type,
    check_order_qty,
)
from sirius.tools.indicators import ATR_PERIOD, atr_series

from .registry import ToolContext, ToolParam, ToolResult, tool

AUTO_STOP_ATR_INTERVAL = "1h"
AUTO_STOP_ATR_MULT = Decimal("2")
AUTO_STOP_ATR_NEED = 120


def _position_amount(row: Mapping[str, Any]) -> Decimal:
    value = row.get("positionAmt", row.get("position_amt", 0))
    try:
        return Decimal(str(value or 0))
    except (InvalidOperation, ValueError):
        return Decimal("0")


def _is_dual_side(mode: Any) -> bool:
    value = mode.get("dualSidePosition") if isinstance(mode, Mapping) else None
    return value is True or str(value).strip().lower() == "true"


def _decimal_or_none(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return result if result.is_finite() else None


def _has_stop_slot(open_algos: Any, symbol: str, side: str) -> bool:
    """True when a whole-position STOP already covers (symbol, side)."""
    if not isinstance(open_algos, list):
        return False
    for row in open_algos:
        if not isinstance(row, dict):
            continue
        if str(row.get("symbol") or "").upper() != symbol:
            continue
        if str(row.get("side") or "").upper() != side:
            continue
        close_flag = row.get("closePosition", row.get("close_position"))
        if not (close_flag is True or str(close_flag).strip().lower() in ("true", "1")):
            continue
        row_type = str(
            row.get("orderType", row.get("type", row.get("origType", ""))) or ""
        ).upper()
        if row_type in ("", "STOP", "STOP_MARKET"):
            return True
    return False


async def _latest_atr(deps: Any, symbol: str) -> Decimal | None:
    """Latest ATR(14) on the auto-stop interval, None when unavailable."""
    cache = getattr(deps, "cache", None)
    if cache is None:
        return None
    try:
        data = await cache.get(symbol, AUTO_STOP_ATR_INTERVAL, AUTO_STOP_ATR_NEED)
    except Exception:
        return None
    rows = [list(row) for row in data.rows] if getattr(data, "rows", None) else []
    if not rows:
        return None
    try:
        values = atr_series(rows, ATR_PERIOD, 1)
    except Exception:
        return None
    if not values:
        return None
    return _decimal_or_none(values[-1].get("atr"))


async def ensure_protective_stop(
    deps: Any, ctx: ToolContext, symbol: str, fallback_entry: Decimal | None
) -> dict[str, Any] | None:
    """Safety net: arm a whole-position STOP at entry reversed by 2x ATR.

    Shared by the place_order hook and the WS protection watcher. Runs
    after an opening fill (or fill event). Existing STOP slots are kept,
    never replaced (a trailed or structure-based STOP always wins).
    Failures are reported in the note, never raised.
    """
    try:
        positions = await deps.client.get_position(symbol)
    except Exception as exc:
        return {"status": "skipped", "detail": f"position unreadable: {exc}"}
    rows = positions if isinstance(positions, list) else []
    live = [
        row for row in rows if isinstance(row, Mapping) and _position_amount(row) != 0
    ]
    if not live:
        return None
    try:
        mode = await deps.client.get_position_mode()
    except Exception:
        mode = None
    dual = _is_dual_side(mode)
    try:
        open_algos = await deps.client.current_algo_open_orders(symbol)
    except Exception:
        open_algos = []
    notes: list[dict[str, Any]] = []
    for row in live:
        amount = _position_amount(row)
        row_side = str(
            row.get("positionSide", row.get("position_side", "")) or ""
        ).upper()
        if dual and row_side in ("LONG", "SHORT"):
            is_long = row_side == "LONG"
            ps_arg: str | None = row_side
        else:
            is_long = amount > 0
            ps_arg = None
        opp = "SELL" if is_long else "BUY"
        if _has_stop_slot(open_algos, symbol, opp):
            notes.append(
                {
                    "symbol": symbol,
                    "status": "kept",
                    "detail": "existing STOP covers the position",
                }
            )
            continue
        entry = (
            _decimal_or_none(row.get("entryPrice", row.get("entry_price")))
            or fallback_entry
        )
        if entry is None or entry <= 0:
            notes.append(
                {
                    "symbol": symbol,
                    "status": "skipped",
                    "detail": "entry price unavailable",
                }
            )
            continue
        atr = await _latest_atr(deps, symbol)
        if atr is None or atr <= 0:
            notes.append(
                {
                    "symbol": symbol,
                    "status": "failed",
                    "detail": "ATR unavailable; place a STOP manually",
                }
            )
            continue
        trigger = (
            entry - AUTO_STOP_ATR_MULT * atr
            if is_long
            else entry + AUTO_STOP_ATR_MULT * atr
        )
        if trigger <= 0:
            notes.append(
                {
                    "symbol": symbol,
                    "status": "skipped",
                    "detail": "computed trigger not positive",
                }
            )
            continue
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": opp,
            "type": "STOP",
            "triggerPrice": str(trigger),
        }
        if ps_arg is not None:
            params["positionSide"] = ps_arg
        placed_stop = await place_protective_order(params, ctx)
        if isinstance(placed_stop, ToolResult):
            notes.append(
                {
                    "symbol": symbol,
                    "status": "failed",
                    "detail": f"{placed_stop.error}; place a STOP manually",
                }
            )
        elif isinstance(placed_stop, dict) and placed_stop.get("replaced") is False:
            notes.append(
                {
                    "symbol": symbol,
                    "status": "kept",
                    "triggerPrice": str(trigger),
                }
            )
        else:
            notes.append(
                {
                    "symbol": symbol,
                    "status": "placed",
                    "triggerPrice": str(trigger),
                }
            )
    if len(notes) == 1:
        return notes[0]
    return {"status": "mixed", "stops": notes}


async def _protective_budget_error(
    client: Any,
    symbol: str,
    side: str,
    requested_qty: str,
    open_algos: Any,
) -> str | None:
    """Reject a partial whose stacked quantity would exceed the position.

    SELL protection covers LONG exposure, BUY covers SHORT. Without
    reduceOnly on algo orders, stacked fills beyond the position would
    flip it at trigger time. Unknown/missing position fails closed.
    """
    try:
        positions = await client.get_position(symbol)
    except Exception:
        positions = None
    if not isinstance(positions, list):
        return format_error(
            ErrorCode.VALIDATION_ERROR, "position unavailable for budget check"
        )
    want_long = side == "SELL"
    covered = Decimal("0")
    found = False
    for row in positions:
        if not isinstance(row, Mapping):
            continue
        amount = _position_amount(row)
        if want_long and amount > 0:
            covered += amount
            found = True
        elif not want_long and amount < 0:
            covered -= amount
            found = True
    if not found or covered <= 0:
        return format_error(
            ErrorCode.VALIDATION_ERROR,
            f"no {'long' if want_long else 'short'} position for {symbol} "
            "partial protection",
        )
    stacked = Decimal("0")
    for row in open_algos if isinstance(open_algos, list) else []:
        if not isinstance(row, dict):
            continue
        if str(row.get("symbol") or "").upper() != symbol:
            continue
        if str(row.get("side") or "").upper() != side:
            continue
        close_flag = row.get("closePosition", row.get("close_position"))
        if close_flag is True or str(close_flag).strip().lower() in ("true", "1"):
            continue
        try:
            stacked += abs(Decimal(str(row.get("quantity") or "0")))
        except (InvalidOperation, ValueError):
            continue
    try:
        requested = abs(Decimal(str(requested_qty)))
    except (InvalidOperation, ValueError):
        return format_error(ErrorCode.VALIDATION_ERROR, "quantity illegal")
    if stacked + requested > covered:
        return format_error(
            ErrorCode.VALIDATION_ERROR,
            f"protective {requested} + existing {stacked} exceeds "
            f"position {covered} for {symbol}",
        )
    return None


async def _derive_order_context(
    client: Any, symbol: str, side: str, requested_position_side: str | None
) -> tuple[str, bool | None]:
    mode = await client.get_position_mode()
    positions = await client.get_position(symbol)
    rows = positions if isinstance(positions, list) else []
    active_rows = [
        row for row in rows if isinstance(row, Mapping) and _position_amount(row) != 0
    ]
    if not _is_dual_side(mode):
        if requested_position_side is not None and (
            not isinstance(requested_position_side, str)
            or requested_position_side.strip().upper() not in ("", "BOTH")
        ):
            raise ValueError(
                "POSITION_SIDE_MISMATCH_IN_ONE_WAY_MODE: "
                "omit positionSide or pass BOTH (LONG/SHORT need Hedge mode)"
            )
        amount = sum((_position_amount(row) for row in active_rows), Decimal("0"))
        closing = (side == "BUY" and amount < 0) or (side == "SELL" and amount > 0)
        return "BOTH", closing

    position_side = (
        requested_position_side.strip().upper() if requested_position_side else None
    )
    if position_side not in {"LONG", "SHORT"}:
        raise ValueError("POSITION_SIDE_REQUIRED_IN_HEDGE_MODE")
    closing = (side == "BUY" and position_side == "SHORT") or (
        side == "SELL" and position_side == "LONG"
    )
    if closing and not any(
        str(row.get("positionSide", row.get("position_side", ""))).upper()
        == position_side
        for row in active_rows
    ):
        raise ValueError("Cannot close an empty hedge position")
    # Hedge closes ride reduce-only too so an oversized close can never
    # flip the position; opens omit the flag (the exchange rejects even
    # an explicit false).
    return position_side, True if closing else None


def _opt_symbol_arg(args: dict[str, Any]) -> str | None | ToolResult:
    symbol = args.get("symbol")
    if symbol is None:
        return None
    if not isinstance(symbol, str) or not symbol.strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol must not be empty")
    return symbol.strip().upper()


async def _symbol_leverage_and_margin(
    client: Any, symbol: str
) -> tuple[int | None, str | None]:
    """Current leverage and margin mode, None when unreadable (fail-closed)."""
    try:
        rows = await client.get_symbol_config(symbol)
    except Exception:
        return None, None
    row = rows[0] if isinstance(rows, list) and rows else {}
    if not isinstance(row, Mapping):
        return None, None
    raw_leverage = row.get("leverage")
    leverage: int | None = None
    if raw_leverage is not None:
        try:
            leverage = int(str(raw_leverage).strip())
        except (TypeError, ValueError):
            leverage = None
    margin = None
    for key in ("marginType", "margin_type"):
        if row.get(key):
            margin = str(row[key])
            break
    return leverage, margin


async def _wallet_balances(client: Any) -> tuple[Decimal | None, Decimal | None]:
    """Return ``(total, available)`` USDT; either None when unreadable.

    Reads the account-wide summary (v3/account) whose totals are computed
    by the exchange itself; never per-asset rows.
    """
    try:
        summary = await client.get_account_summary()
    except Exception:
        return None, None
    if not isinstance(summary, Mapping):
        return None, None
    total = _first_decimal(summary, ("totalWalletBalance",))
    available = _first_decimal(summary, ("availableBalance",))
    return total, available


def _first_decimal(row: Mapping[str, Any], keys: tuple[str, ...]) -> Decimal | None:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip() != "":
            try:
                return Decimal(str(value).strip())
            except (InvalidOperation, ValueError):
                continue
    return None


def _decimal_text(value: Any, field: str) -> str:
    """Coerce LLM numeric input to the decimal string the exchange wants.

    Schema says string (precision safety), but models often emit raw numbers.
    Accept str/int/float here so a numeric ``quantity`` self-corrects instead
    of bouncing on registry type validation; bools and junk still fail.
    """
    if isinstance(value, bool):
        raise ValueError(f'{field} must be a decimal string, e.g. "0.001"')
    if isinstance(value, (int, float)):
        text = repr(value)
    elif isinstance(value, str) and value.strip():
        text = value.strip()
    else:
        raise ValueError(f'{field} must be a decimal string, e.g. "0.001"')
    try:
        Decimal(text)
    except (InvalidOperation, ValueError):
        raise ValueError(f'{field} must be a decimal string, e.g. "0.001"') from None
    return text


async def _mark_price(client: Any, symbol: str) -> Decimal | None:
    try:
        value = await client.mark_price(symbol)
    except Exception:
        return None
    if isinstance(value, list):
        value = value[0] if value else None
    if not isinstance(value, Mapping):
        return None
    for key in ("markPrice", "mark_price", "price"):
        raw = value.get(key)
        if raw is not None and str(raw).strip() != "":
            try:
                price = Decimal(str(raw).strip())
            except (InvalidOperation, ValueError):
                continue
            return price if price > 0 else None
    return None


@tool(
    code="get_position",
    description="Current positions with exposure, entry/mark, PnL and leverage. Omit symbol for all.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT; omit to return all",
        )
    ],
    concurrency_safe=True,
)
async def get_position(args: dict[str, Any], ctx: ToolContext) -> Any:
    sym = _opt_symbol_arg(args)
    if isinstance(sym, ToolResult):
        return sym
    try:
        return await ctx.require_deps().client.get_position(sym)
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="get_open_orders",
    description="Current open orders. Omit symbol for all.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT; omit to return all",
        )
    ],
    concurrency_safe=True,
)
async def get_open_orders(args: dict[str, Any], ctx: ToolContext) -> Any:
    sym = _opt_symbol_arg(args)
    if isinstance(sym, ToolResult):
        return sym
    try:
        return await ctx.require_deps().client.get_open_orders(sym)
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="query_order",
    description="Order status. Requires orderId or origClientOrderId.",
    params=[
        ToolParam(
            name="symbol", type="string", description="Trading pair", required=True
        ),
        ToolParam(name="orderId", type="integer", description="Order ID"),
        ToolParam(
            name="origClientOrderId", type="string", description="Client order ID"
        ),
    ],
    concurrency_safe=True,
)
async def query_order(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    order_id = args.get("orderId")
    client_oid = args.get("origClientOrderId")
    if order_id is None and not client_oid:
        return ToolResult.fail(
            "VALIDATION_ERROR: orderId or origClientOrderId is required "
            "(can use the orderId returned by place_order)"
        )
    if isinstance(order_id, bool) or (
        isinstance(order_id, float) and not order_id.is_integer()
    ):
        return ToolResult.fail("VALIDATION_ERROR: orderId illegal")
    try:
        oid = int(order_id) if order_id is not None else None
    except (TypeError, ValueError):
        return ToolResult.fail("VALIDATION_ERROR: orderId illegal")
    try:
        return await ctx.require_deps().client.query_order(
            str(symbol).strip().upper(),
            order_id=oid,
            orig_client_order_id=client_oid,
        )
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="cancel_order",
    description="Cancel a specific order. Requires orderId or origClientOrderId.",
    params=[
        ToolParam(
            name="symbol", type="string", description="Trading pair", required=True
        ),
        ToolParam(name="orderId", type="integer", description="Order ID"),
        ToolParam(
            name="origClientOrderId", type="string", description="Client order ID"
        ),
    ],
    concurrency_safe=False,
)
async def cancel_order(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    order_id = args.get("orderId")
    client_oid = args.get("origClientOrderId")
    if order_id is None and not client_oid:
        return ToolResult.fail(
            "VALIDATION_ERROR: orderId or origClientOrderId is required "
            "(can use the orderId returned by place_order)"
        )
    if isinstance(order_id, bool) or (
        isinstance(order_id, float) and not order_id.is_integer()
    ):
        return ToolResult.fail("VALIDATION_ERROR: orderId illegal")
    try:
        oid = int(order_id) if order_id is not None else None
    except (TypeError, ValueError):
        return ToolResult.fail("VALIDATION_ERROR: orderId illegal")
    try:
        return await ctx.require_deps().client.cancel_order(
            str(symbol).strip().upper(),
            order_id=oid,
            orig_client_order_id=client_oid,
        )
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="cancel_all_orders",
    description="Cancel all open orders for a symbol.",
    params=[
        ToolParam(
            name="symbol", type="string", description="Trading pair", required=True
        )
    ],
    concurrency_safe=False,
)
async def cancel_all_orders(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    try:
        return await ctx.require_deps().client.cancel_all_orders(
            str(symbol).strip().upper()
        )
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="modify_order",
    description="Modify an order. Quantity and price are both required.",
    params=[
        ToolParam(
            name="symbol", type="string", description="Trading pair", required=True
        ),
        ToolParam(
            name="orderId", type="integer", description="Order ID", required=True
        ),
        ToolParam(
            name="side",
            type="string",
            description="Side",
            required=True,
            enums=["BUY", "SELL"],
        ),
        ToolParam(
            name="quantity",
            type="string",
            description="New quantity",
            required=True,
        ),
        ToolParam(
            name="price",
            type="string",
            description="New price",
            required=True,
        ),
    ],
    concurrency_safe=False,
)
async def modify_order(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    order_id = args.get("orderId")
    side = args.get("side")
    qty = args.get("quantity")
    price = args.get("price")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    if order_id is None:
        return ToolResult.fail("VALIDATION_ERROR: orderId is required")
    if not side or str(side).strip().upper() not in ("BUY", "SELL"):
        return ToolResult.fail("VALIDATION_ERROR: side illegal")
    if not qty or not price:
        return ToolResult.fail("VALIDATION_ERROR: quantity and price are required")
    if isinstance(order_id, bool) or (
        isinstance(order_id, float) and not order_id.is_integer()
    ):
        return ToolResult.fail("VALIDATION_ERROR: orderId illegal")
    try:
        oid = int(order_id)
    except (TypeError, ValueError):
        return ToolResult.fail("VALIDATION_ERROR: orderId illegal")
    try:
        return await ctx.require_deps().client.modify_order(
            str(symbol).strip().upper(),
            oid,
            str(side).strip().upper(),
            quantity=str(qty) if qty else None,
            price=str(price) if price else None,
        )
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="place_order",
    description="Open or close a position (MARKET or LIMIT). Leverage, margin-mode and notional caps are enforced with structured errors. reduceOnly is derived, never passed. Closing orders are reduce-only. MARKET notional estimated at mark price. An opening fill auto-arms a whole-position STOP at entry minus/plus 2x ATR(1h) when no STOP covers it; check the auto_stop field and replace it with a structure-based STOP.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT",
            required=True,
        ),
        ToolParam(
            name="side",
            type="string",
            description="Side, BUY to open long or close short, SELL to open short or close long",
            required=True,
            enums=["BUY", "SELL"],
        ),
        ToolParam(
            name="type",
            type="string",
            description="Order type",
            required=True,
            enums=["MARKET", "LIMIT"],
        ),
        ToolParam(
            name="quantity",
            type="string",
            description='Quantity as decimal string, e.g. "0.001"; must be greater than zero',
            required=True,
        ),
        ToolParam(
            name="price",
            type="string",
            description='Limit price as decimal string, e.g. "90000"; required for LIMIT, must be greater than zero; ignored for MARKET',
        ),
        ToolParam(
            name="positionSide",
            type="string",
            description="Optional in one-way mode (omit, auto BOTH); required LONG/SHORT in Hedge mode",
            enums=["BOTH", "LONG", "SHORT"],
        ),
        ToolParam(
            name="timeInForce",
            type="string",
            description="Time in force for LIMIT, defaults to GTC when omitted",
            enums=["GTC", "IOC", "FOK"],
        ),
    ],
    concurrency_safe=False,
)
async def place_order(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    side = args.get("side")
    type_ = args.get("type")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "symbol is required")
        )
    if not side or not str(side).strip():
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "side is required")
        )
    if not type_ or not str(type_).strip():
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "type is required")
        )
    side_u = str(side).strip().upper()
    type_u = str(type_).strip().upper()
    if side_u not in ("BUY", "SELL"):
        return ToolResult.fail(
            format_error(
                ErrorCode.VALIDATION_ERROR, f"side must be BUY or SELL: {side}"
            )
        )
    if type_u not in ("MARKET", "LIMIT"):
        return ToolResult.fail(
            format_error(
                ErrorCode.VALIDATION_ERROR, f"type must be MARKET or LIMIT: {type_}"
            )
        )
    qty_raw = args.get("quantity")
    price_raw = args.get("price")
    try:
        qty_text: str | None = _decimal_text(qty_raw, "quantity") if qty_raw else None
    except ValueError as exc:
        return ToolResult.fail(format_error(ErrorCode.VALIDATION_ERROR, str(exc)))
    try:
        price_text: str | None = (
            _decimal_text(price_raw, "price") if price_raw else None
        )
    except ValueError as exc:
        return ToolResult.fail(format_error(ErrorCode.VALIDATION_ERROR, str(exc)))
    if type_u == "MARKET" and not qty_text:
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "MARKET requires quantity")
        )
    if type_u == "LIMIT" and (not qty_text or not price_text):
        return ToolResult.fail(
            format_error(
                ErrorCode.VALIDATION_ERROR, "LIMIT requires quantity and price"
            )
        )
    try:
        qty_dec = Decimal(qty_text) if qty_text else None
    except (InvalidOperation, ValueError):
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "quantity must be a number")
        )
    if qty_dec is not None and qty_dec <= 0:
        return ToolResult.fail(
            format_error(
                ErrorCode.VALIDATION_ERROR, "quantity must be greater than zero"
            )
        )
    price_dec: Decimal | None = None
    if type_u == "LIMIT" and price_text:
        try:
            price_dec = Decimal(price_text)
        except (InvalidOperation, ValueError):
            return ToolResult.fail(
                format_error(ErrorCode.VALIDATION_ERROR, "price must be a number")
            )
        if price_dec <= 0:
            return ToolResult.fail(
                format_error(
                    ErrorCode.VALIDATION_ERROR, "price must be greater than zero"
                )
            )
    ps = args.get("positionSide")
    ps_text: str | None = None
    if isinstance(ps, str) and ps.strip():
        ps_text = ps.strip().upper()
        if ps_text not in ("BOTH", "LONG", "SHORT"):
            return ToolResult.fail(
                format_error(ErrorCode.VALIDATION_ERROR, f"positionSide illegal: {ps}")
            )
    elif ps is not None:
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "positionSide illegal")
        )
    tif = args.get("timeInForce")
    tif_text: str | None = None
    if isinstance(tif, str) and tif.strip():
        tif_text = tif.strip().upper()
        if tif_text not in ("GTC", "IOC", "FOK"):
            return ToolResult.fail(
                format_error(ErrorCode.VALIDATION_ERROR, f"timeInForce illegal: {tif}")
            )
    elif tif is not None:
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "timeInForce illegal")
        )
    deps = ctx.require_deps()
    risk: RiskConfig = deps.risk
    sym_u = str(symbol).strip().upper()
    try:
        leverage, margin_type = await _symbol_leverage_and_margin(deps.client, sym_u)
        if leverage is None:
            return ToolResult.fail(
                format_error(ErrorCode.VALIDATION_ERROR, "leverage state unavailable")
            )
        if check_leverage(leverage, risk) is not None:
            return ToolResult.fail(
                format_error(
                    ErrorCode.LEVERAGE_LIMIT_EXCEEDED,
                    f"actual={leverage}, maximum={risk.max_leverage}. "
                    "Call set_leverage down first.",
                )
            )
        margin_error = check_margin_type(margin_type, risk)
        if margin_error is not None:
            return ToolResult.fail(
                format_error(
                    margin_error,
                    f"current={margin_type}, required={risk.required_margin_type}. "
                    f"Call set_margin_type({risk.required_margin_type}) first.",
                )
            )
        if qty_dec is not None:
            if price_dec is None:
                price_dec = await _mark_price(deps.client, sym_u)
            total, available = await _wallet_balances(deps.client)
            if price_dec is None or total is None or available is None:
                return ToolResult.fail(
                    format_error(
                        ErrorCode.BALANCE_INSUFFICIENT,
                        "price or balance unavailable",
                    )
                )
            # The cap is per-order margin * this symbol's actual leverage.
            notional_error, detail = check_order_qty(
                qty_dec, price_dec, total, available, risk, leverage
            )
            if notional_error is not None:
                return ToolResult.fail(format_error(notional_error, detail))
        derived_side, reduce_only = await _derive_order_context(
            deps.client,
            sym_u,
            side_u,
            ps_text,
        )
        client_order_id = await deps.client_order_id(ctx.trace_id)
        placed = await deps.client.place_order(
            symbol=sym_u,
            side=side_u,
            type=type_u,
            quantity=qty_text,
            price=price_text if type_u == "LIMIT" else None,
            position_side=derived_side,
            time_in_force=tif_text,
            reduce_only=reduce_only,
            client_order_id=client_order_id,
        )
        if isinstance(placed, dict) and "clientOrderId" not in placed:
            placed = {**placed, "clientOrderId": client_order_id}
        # Safety net: an opening fill without STOP cover must not leave
        # naked. Existing STOPs are kept; failures are reported in-band so
        # the caller can place one manually. Never breaks the order result.
        if not reduce_only:
            try:
                auto_note = await ensure_protective_stop(deps, ctx, sym_u, price_dec)
            except Exception as exc:
                auto_note = {
                    "status": "failed",
                    "detail": f"auto STOP error: {exc}; place a STOP manually",
                }
            if auto_note is not None and isinstance(placed, dict):
                placed = {**placed, "auto_stop": auto_note}
        return placed
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="set_leverage",
    description="Adjust leverage for a symbol within the configured maximum. Exceeding the cap is rejected with LEVERAGE_LIMIT_EXCEEDED.",
    params=[
        ToolParam(
            name="symbol", type="string", description="Trading pair", required=True
        ),
        ToolParam(
            name="leverage", type="integer", description="Leverage", required=True
        ),
    ],
    concurrency_safe=False,
)
async def set_leverage(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    lev = args.get("leverage")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    if lev is None:
        return ToolResult.fail("VALIDATION_ERROR: leverage is required")
    if type(lev) is not int:
        return ToolResult.fail("VALIDATION_ERROR: leverage illegal")
    deps = ctx.require_deps()
    if check_leverage(lev, deps.risk) is not None:
        return ToolResult.fail(
            format_error(
                ErrorCode.LEVERAGE_LIMIT_EXCEEDED,
                f"requested={lev}, maximum={deps.risk.max_leverage}",
            )
        )
    try:
        return await deps.client.set_leverage(str(symbol).strip().upper(), lev)
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="set_margin_type",
    description="Switch margin mode.",
    params=[
        ToolParam(
            name="symbol", type="string", description="Trading pair", required=True
        ),
        ToolParam(
            name="marginType",
            type="string",
            description="Margin type",
            required=True,
            enums=["CROSSED", "ISOLATED"],
        ),
    ],
    concurrency_safe=False,
)
async def set_margin_type(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    mt = args.get("marginType")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    if not mt or str(mt).strip().upper() not in ("CROSSED", "ISOLATED"):
        return ToolResult.fail("VALIDATION_ERROR: marginType illegal")
    try:
        return await ctx.require_deps().client.set_margin_type(
            str(symbol).strip().upper(), str(mt).strip().upper()
        )
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="place_protective_order",
    description="Exchange-held protective order (STOP or TAKE_PROFIT), triggered at mark price by default. Omit closePosition and quantity for whole-position close; omit closePosition with quantity for partial close. One order per symbol/side/type (-4130 on duplicate).",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT",
            required=True,
        ),
        ToolParam(
            name="side",
            type="string",
            description="Side, BUY to close SHORT, SELL to close LONG",
            required=True,
            enums=["BUY", "SELL"],
        ),
        ToolParam(
            name="type",
            type="string",
            description="Protective type",
            required=True,
            enums=["STOP", "TAKE_PROFIT"],
        ),
        ToolParam(
            name="triggerPrice",
            type="string",
            description="Trigger price, must be positive",
            required=True,
        ),
        ToolParam(
            name="quantity",
            type="string",
            description="Quantity for partial close; required when closePosition=false, must be omitted when closePosition=true",
        ),
        ToolParam(
            name="closePosition",
            type="boolean",
            description="Close entire position. Omit with no quantity for whole-position close (true); omit with quantity for partial close (false). Only one true order per symbol/side",
        ),
        ToolParam(
            name="workingType",
            type="string",
            description="Trigger reference price, defaults to MARK_PRICE",
            enums=["MARK_PRICE", "CONTRACT_PRICE"],
        ),
        ToolParam(
            name="positionSide",
            type="string",
            description="Hedge-mode side. Optional in one-way mode (auto BOTH); in Hedge mode pass LONG/SHORT",
            enums=["BOTH", "LONG", "SHORT"],
        ),
    ],
    concurrency_safe=False,
)
async def place_protective_order(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    side = args.get("side")
    type_ = args.get("type")
    trigger = args.get("triggerPrice")
    qty_raw = args.get("quantity")
    close_raw = args.get("closePosition")
    working_raw = args.get("workingType")
    ps = args.get("positionSide")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "symbol is required")
        )
    if not side or str(side).strip().upper() not in ("BUY", "SELL"):
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "side must be BUY or SELL")
        )
    if not type_ or str(type_).strip().upper() not in ("STOP", "TAKE_PROFIT"):
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "type must be STOP or TAKE_PROFIT")
        )
    if trigger is None or str(trigger).strip() == "":
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "triggerPrice is required")
        )
    try:
        trigger_dec = Decimal(str(trigger).strip())
    except (InvalidOperation, ValueError):
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "triggerPrice must be a number")
        )
    if not trigger_dec.is_finite() or trigger_dec <= 0:
        return ToolResult.fail(
            format_error(
                ErrorCode.VALIDATION_ERROR, "triggerPrice must be greater than zero"
            )
        )
    qty_text: str | None = None
    if qty_raw is not None:
        try:
            qty_text = _decimal_text(qty_raw, "quantity")
        except ValueError as exc:
            return ToolResult.fail(format_error(ErrorCode.VALIDATION_ERROR, str(exc)))
        if Decimal(qty_text) <= 0:
            return ToolResult.fail(
                format_error(
                    ErrorCode.VALIDATION_ERROR, "quantity must be greater than zero"
                )
            )
    # closePosition: boolean (strict). Omitted -> infer from quantity:
    # quantity present means partial (false), otherwise whole-position (true).
    close_pos: bool
    if close_raw is None and "closePosition" not in args:
        close_pos = False if qty_text else True
    elif type(close_raw) is bool:
        close_pos = close_raw
    elif isinstance(close_raw, str):
        # Unreachable via execute() (registry rejects non-boolean), kept for
        # direct calls: accept legacy "true"/"false" with explicit migration.
        lowered = close_raw.strip().lower()
        if lowered in ("true", "1", "yes"):
            close_pos = True
        elif lowered in ("false", "0", "no"):
            close_pos = False
        else:
            return ToolResult.fail(
                format_error(
                    ErrorCode.VALIDATION_ERROR,
                    "closePosition must be a boolean true/false",
                )
            )
    else:
        return ToolResult.fail(
            format_error(
                ErrorCode.VALIDATION_ERROR,
                "closePosition must be a boolean true/false",
            )
        )
    if close_pos and qty_text:
        return ToolResult.fail(
            format_error(
                ErrorCode.VALIDATION_ERROR,
                "quantity must be omitted when closePosition=true",
            )
        )
    if not close_pos and not qty_text:
        return ToolResult.fail(
            format_error(
                ErrorCode.VALIDATION_ERROR,
                "quantity is required when closePosition=false",
            )
        )
    working = "MARK_PRICE"
    if isinstance(working_raw, str) and working_raw.strip():
        working = working_raw.strip().upper()
        if working not in ("MARK_PRICE", "CONTRACT_PRICE"):
            return ToolResult.fail(
                format_error(ErrorCode.VALIDATION_ERROR, "workingType illegal")
            )
    elif working_raw is not None:
        return ToolResult.fail(
            format_error(ErrorCode.VALIDATION_ERROR, "workingType illegal")
        )
    type_map = {"STOP": "STOP_MARKET", "TAKE_PROFIT": "TAKE_PROFIT_MARKET"}
    algo_type = type_map[str(type_).strip().upper()]
    deps = ctx.require_deps()
    sym_u = str(symbol).strip().upper()
    side_u = str(side).strip().upper()
    try:
        position_side: str | None = None
        if isinstance(ps, str) and ps.strip():
            position_side = ps.strip().upper()
        elif ps is not None:
            return ToolResult.fail(
                format_error(ErrorCode.VALIDATION_ERROR, "positionSide illegal")
            )
        else:
            try:
                position_side, _ = await _derive_order_context(
                    deps.client,
                    sym_u,
                    side_u,
                    None,
                )
            except ValueError as exc:
                return ToolResult.fail(
                    format_error(
                        ErrorCode.VALIDATION_ERROR,
                        f"{exc} (Hedge mode: pass positionSide LONG/SHORT explicitly)",
                    )
                )
        # One slot per (symbol, side, type): the exchange holds one
        # whole-position STOP and one whole-position TAKE_PROFIT side by
        # side, same for partials. An identical order is a no-op; a moved
        # one replaces only its own slot-mate, never the other type.
        try:
            open_algos = await deps.client.current_algo_open_orders(sym_u)
        except Exception:
            open_algos = []
        slotmates: list[dict[str, Any]] = []
        for row in open_algos if isinstance(open_algos, list) else []:
            if not isinstance(row, dict):
                continue
            if str(row.get("symbol") or "").upper() != sym_u:
                continue
            if str(row.get("side") or "").upper() != side_u:
                continue
            close_flag = row.get("closePosition", row.get("close_position"))
            is_close = close_flag is True or str(close_flag).strip().lower() in (
                "true",
                "1",
            )
            if is_close != close_pos:
                continue
            row_type = str(
                row.get("orderType", row.get("type", row.get("origType", ""))) or ""
            ).upper()
            if row_type and row_type != algo_type:
                continue
            try:
                same_trigger = (
                    Decimal(
                        str(row.get("triggerPrice", row.get("trigger_price")) or "")
                    )
                    == trigger_dec
                )
            except (InvalidOperation, ValueError):
                same_trigger = False
            if not same_trigger:
                slotmates.append(row)
                continue
            if not close_pos:
                if qty_text is None:
                    slotmates.append(row)
                    continue
                try:
                    same_qty = Decimal(str(row.get("quantity") or "")) == Decimal(
                        qty_text
                    )
                except (InvalidOperation, ValueError):
                    same_qty = False
                if not same_qty:
                    slotmates.append(row)
                    continue
            kept = {**row, "replaced": False}
            return kept
        if not close_pos:
            budget_error = await _protective_budget_error(
                deps.client, sym_u, side_u, qty_text or "0", open_algos
            )
            if budget_error is not None:
                return ToolResult.fail(budget_error)
        for row in slotmates:
            aid = row.get("algoId", row.get("algo_id"))
            if aid is None:
                continue
            try:
                aid_int = int(aid)
            except (TypeError, ValueError):
                continue
            try:
                await deps.client.cancel_algo_order(algo_id=aid_int)
            except (TypeError, ValueError):
                continue
        placed = await deps.client.new_algo_order(
            symbol=sym_u,
            side=side_u,
            type=algo_type,
            trigger_price=str(trigger).strip(),
            close_position=close_pos,
            quantity=qty_text if not close_pos else None,
            position_side=position_side,
            working_type=working,
            client_algo_id=await deps.client_order_id(ctx.trace_id),
            # Partial one-way closes ride reduce-only so stacked levels
            # can never flip the position. Anything else omits the flag
            # entirely: the exchange rejects even an explicit false (-1106).
            reduce_only=True if (not close_pos and position_side == "BOTH") else None,
        )
        if isinstance(placed, dict) and "replaced" not in placed:
            placed = {**placed, "replaced": True}
        return placed
    except Exception as exc:
        msg = str(exc)
        if "-4130" in msg:
            return ToolResult.fail(
                f"{msg} — An existing closePosition=true order exists for "
                "this symbol/side (only one allowed). Call "
                "cancel_protective_order(symbol) to replace it, or add levels "
                "with closePosition=false plus quantity."
            )
        return ToolResult.fail(msg)


@tool(
    code="get_protective_orders",
    description="List exchange-held protective algo orders for a symbol. Omit symbol for all.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT; omit to return all",
        )
    ],
    concurrency_safe=True,
)
async def get_protective_orders(args: dict[str, Any], ctx: ToolContext) -> Any:
    sym = _opt_symbol_arg(args)
    if isinstance(sym, ToolResult):
        return sym
    try:
        return await ctx.require_deps().client.current_algo_open_orders(sym)
    except Exception as exc:
        return ToolResult.fail(str(exc))


@tool(
    code="cancel_protective_order",
    description="Cancel active protective algo orders for a symbol.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT",
            required=True,
        ),
        ToolParam(
            name="algoId",
            type="integer",
            description="Algo order ID to cancel; omit to cancel all for the symbol",
        ),
    ],
    concurrency_safe=False,
)
async def cancel_protective_order(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    algo_id = args.get("algoId")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    deps = ctx.require_deps()
    try:
        sym_u = str(symbol).strip().upper()
        if algo_id is not None:
            if type(algo_id) is not int:
                return ToolResult.fail("VALIDATION_ERROR: algoId illegal")
            return await deps.client.cancel_algo_order(algo_id=algo_id)
        open_algos = await deps.client.current_algo_open_orders(sym_u)
        cancelled = []
        for row in open_algos if isinstance(open_algos, list) else []:
            if not isinstance(row, dict):
                continue
            if str(row.get("symbol") or "").upper() != sym_u:
                continue
            aid = row.get("algoId") or row.get("algo_id")
            if aid is None:
                continue
            try:
                aid_int = int(aid)
            except (TypeError, ValueError):
                continue
            try:
                await deps.client.cancel_algo_order(algo_id=aid_int)
                cancelled.append(aid_int)
            except (TypeError, ValueError):
                continue
        return {"cancelled": cancelled, "symbol": sym_u}
    except Exception as exc:
        return ToolResult.fail(str(exc))
