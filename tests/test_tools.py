"""Tests for the 36 tools (Fake exchange/cache, no network)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from fake_binance import FakeBinance

from sirius.tools import (
    IdGenerator,
    ToolContext,
    ToolDeps,
    Toolsets,
    execute,
    list_specs,
    tool_fingerprint,
)
from sirius.tools.kline_cache import KlineCache


def _klines(n: int = 200) -> list[list[object]]:
    return [
        [i, c - 1, c + 1, c - 2, c, 10.0] for i, c in enumerate(range(100, 100 + n))
    ]


def _ctx(
    exchange: FakeBinance | None = None,
    history: Any | None = None,
) -> tuple[ToolContext, FakeBinance]:
    exchange = exchange or FakeBinance()

    async def fetch(symbol: str, interval: str, limit: int) -> Any:
        return await exchange.klines(symbol, interval, limit)

    deps = ToolDeps(
        client=exchange,
        cache=KlineCache(fetch),
        ids=IdGenerator(),
        history=history,
    )
    return ToolContext(trace_id="trace1234", deps=deps), exchange


class FakeHistory:
    """Canned sync-ledger stand-in for the history tools."""

    def __init__(
        self,
        trades: list[dict[str, Any]] | None = None,
        orders: list[dict[str, Any]] | None = None,
    ) -> None:
        self.trades = trades or []
        self.orders = orders or []
        self.calls: list[tuple[Any, ...]] = []

    async def list_trade_history(
        self, symbol: str | None = None, status: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        self.calls.append(("trades", symbol, status, limit))
        return list(self.trades)

    async def list_order_history(
        self, symbol: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        self.calls.append(("orders", symbol, limit))
        return list(self.orders)


def test_registry_rejects_bad_calls() -> None:
    assert len(list_specs()) == 36
    assert tool_fingerprint() == tool_fingerprint()
    assert (
        len(Toolsets.MARKET)
        + len(Toolsets.ACCOUNT)
        + len(Toolsets.TRADE)
        + len(Toolsets.HISTORY)
        == 36
    )


def test_concurrency_labels() -> None:
    from sirius.tools import get_spec

    safe = {
        "calc_atr",
        "calc_boll",
        "calc_ema",
        "calc_macd",
        "calc_obv",
        "calc_rsi",
        "convert_time",
        "get_balance",
        "get_commission",
        "get_klines",
        "get_server_time",
        "get_leverage_bracket",
        "get_mark_price",
        "get_open_interest",
        "get_open_orders",
        "get_position",
        "get_position_mode",
        "get_protective_orders",
        "get_trade_history",
        "get_order_history",
        "get_global_long_short",
        "get_top_trader_accounts",
        "get_top_trader_positions",
        "get_taker_buy_sell",
        "get_symbol_config",
        "get_ticker_24hr",
        "get_tradable_symbols",
        "query_order",
    }
    write = {
        "cancel_all_orders",
        "cancel_order",
        "cancel_protective_order",
        "modify_order",
        "place_order",
        "place_protective_order",
        "set_leverage",
        "set_margin_type",
    }
    assert safe | write == {spec.code for spec in list_specs()}
    for code in safe:
        assert get_spec(code) is not None
        assert get_spec(code).concurrency_safe is True, code
    for code in write:
        assert get_spec(code) is not None
        assert get_spec(code).concurrency_safe is False, code


@pytest.mark.asyncio
async def test_execute_validation() -> None:
    ctx, _ = _ctx()
    assert (await execute("nope", {}, ctx)).success is False
    assert (await execute("get_klines", {"symbol": "BTCUSDT"}, ctx)).success is False
    bad = await execute(
        "get_klines", {"symbol": "BTCUSDT", "interval": "9m", "bogus": 1}, ctx
    )
    assert bad.success is False
    num = await execute("set_leverage", {"symbol": "BTCUSDT", "leverage": "5"}, ctx)
    assert num.success is False
    # Inverted time range fails fast.
    inverted = await execute(
        "get_klines",
        {"symbol": "BTCUSDT", "interval": "1h", "startTime": 2, "endTime": 1},
        ctx,
    )
    assert inverted.success is False
    assert "endTime" in (inverted.error or "")
    bad_ms = await execute(
        "get_klines",
        {"symbol": "BTCUSDT", "interval": "1h", "startTime": "abc"},
        ctx,
    )
    assert bad_ms.success is False


@pytest.mark.asyncio
async def test_market_klines_and_indicators_share_cache() -> None:
    ctx, exchange = _ctx()
    exchange.set_klines("BTCUSDT", "1h", _klines())
    klines = await execute(
        "get_klines", {"symbol": "BTCUSDT", "interval": "1h", "limit": 10}, ctx
    )
    assert klines.success is True
    assert len(klines.value()) == 10
    rsi = await execute(
        "calc_rsi", {"symbol": "BTCUSDT", "interval": "1h", "limit": 20}, ctx
    )
    assert rsi.success is True
    assert rsi.value()["symbol"] == "BTCUSDT"
    assert len(rsi.value()["values"]) == 20
    assert rsi.value()["zone"] in ("OVERBOUGHT", "OVERSOLD", "NEUTRAL", None)
    assert ctx.deps.cache.misses == 1  # second read served from cache
    assert (await execute("calc_rsi", {"symbol": " "}, ctx)).success is False
    assert (
        await execute("calc_ema", {"symbol": "BTCUSDT", "limit": 0}, ctx)
    ).success is True  # clamped, not silent default
    assert (
        await execute("calc_boll", {"symbol": "BTCUSDT", "interval": ""}, ctx)
    ).success is False


@pytest.mark.asyncio
async def test_calc_single_tools_shapes() -> None:
    ctx, exchange = _ctx()
    exchange.set_klines("BTCUSDT", "1h", _klines())
    shapes = {
        "calc_rsi": {"values", "latest", "zone"},
        "calc_atr": {"values", "latest"},
        "calc_boll": {"values", "latest"},
        "calc_ema": {"values", "latest", "position"},
        "calc_macd": {"values", "latest"},
        "calc_obv": {"values", "latest"},
    }
    for code, keys in shapes.items():
        result = await execute(
            code,
            {"symbol": "BTCUSDT", "interval": "1h", "limit": 15},
            ctx,
        )
        assert result.success is True, code
        assert keys <= set(result.value()), code
        assert result.value()["symbol"] == "BTCUSDT", code
        assert result.value()["interval"] == "1h", code


@pytest.mark.asyncio
async def test_klines_time_range_bypasses_cache() -> None:
    ctx, exchange = _ctx()
    exchange.set_klines("BTCUSDT", "1h", _klines())
    ranged = await execute(
        "get_klines",
        {"symbol": "BTCUSDT", "interval": "1h", "startTime": 10, "endTime": 19},
        ctx,
    )
    assert ranged.success is True
    rows = ranged.value()
    assert len(rows) == 10
    assert rows[0][0] == 10 and rows[-1][0] == 19
    # Ranged reads never touch the recent-window cache.
    assert ctx.deps.cache.misses == 0
    recent = await execute(
        "get_klines", {"symbol": "BTCUSDT", "interval": "1h", "limit": 5}, ctx
    )
    assert len(recent.value()) == 5


@pytest.mark.asyncio
async def test_market_reads() -> None:
    ctx, _ = _ctx()
    clock = await execute("get_server_time", {}, ctx)
    assert clock.success is True
    assert clock.value() == {"serverTime": 1719900000000}


@pytest.mark.asyncio
async def test_convert_time() -> None:
    ctx, _ = _ctx()
    to_dt = await execute(
        "convert_time", {"mode": "ms_to_datetime", "value": "1719900000000"}, ctx
    )
    assert to_dt.success is True
    assert to_dt.value() == {"mode": "ms_to_datetime", "result": "2024-07-02T06:00:00Z"}
    # Numeric ms self-corrects through registry string coercion.
    num = await execute(
        "convert_time", {"mode": "ms_to_datetime", "value": 1719900000000}, ctx
    )
    assert num.success is True
    to_ms = await execute(
        "convert_time",
        {"mode": "datetime_to_ms", "value": "2024-07-02T06:00:00Z"},
        ctx,
    )
    assert to_ms.value() == {"mode": "datetime_to_ms", "result": 1719900000000}
    day = await execute(
        "convert_time", {"mode": "datetime_to_ms", "value": "2024-07-02"}, ctx
    )
    assert day.value()["result"] == 1719878400000
    bad = await execute(
        "convert_time", {"mode": "datetime_to_ms", "value": "07/02/2024"}, ctx
    )
    assert bad.success is False
    neg = await execute("convert_time", {"mode": "ms_to_datetime", "value": "-1"}, ctx)
    assert neg.success is False
    syms = await execute("get_tradable_symbols", {}, ctx)
    assert [r["symbol"] for r in syms.value()] == ["BTCUSDT", "ETHUSDT"]
    assert all(
        set(r)
        == {
            "symbol",
            "lastPrice",
            "priceChangePercent",
            "quoteVolume",
            "avgTradeValue",
            "isTradFi",
        }
        for r in syms.value()
    )
    ticker = await execute("get_ticker_24hr", {"symbol": "BTCUSDT"}, ctx)
    assert ticker.value()["symbol"] == "BTCUSDT"
    assert (await execute("get_ticker_24hr", {"symbol": " "}, ctx)).success is False
    senti = await execute(
        "get_global_long_short", {"symbol": "BTCUSDT", "period": "1h"}, ctx
    )
    assert senti.success is True
    assert senti.value()["symbol"] == "BTCUSDT"
    for code in (
        "get_top_trader_accounts",
        "get_top_trader_positions",
        "get_taker_buy_sell",
    ):
        one = await execute(code, {"symbol": "BTCUSDT", "period": "1h"}, ctx)
        assert one.success is True, code
        assert one.value()["period"] == "1h", code
    assert (
        await execute("get_taker_buy_sell", {"symbol": " ", "period": "1h"}, ctx)
    ).success is False
    assert (
        await execute(
            "get_global_long_short",
            {"symbol": "BTCUSDT", "period": "1h", "limit": "abc"},
            ctx,
        )
    ).success is False
    mark = await execute("get_mark_price", {"symbol": "BTCUSDT"}, ctx)
    assert mark.success is True
    assert mark.value()["symbol"] == "BTCUSDT"
    assert mark.value()["lastFundingRate"] == "0.0001"
    oi = await execute("get_open_interest", {"symbol": "BTCUSDT"}, ctx)
    assert oi.success is True
    assert oi.value()["openInterest"] == "100"
    assert (await execute("get_mark_price", {}, ctx)).success is False


@pytest.mark.asyncio
async def test_tradable_symbols_uses_config_not_args() -> None:
    class TickerExchange(FakeBinance):
        async def get_ticker_24hr(
            self, symbol: str | None = None
        ) -> list[dict[str, object]] | dict[str, object]:
            return [
                {"symbol": "BTCUSDT", "quoteVolume": "1000000", "count": 100},
                {"symbol": "ETHUSDT", "quoteVolume": "10", "count": 100},
            ]

    exchange = TickerExchange()
    ctx, _ = _ctx(exchange)
    assert ctx.deps.min_avg_trade_value_usd == 50.0
    filtered = await execute("get_tradable_symbols", {}, ctx)
    assert [r["symbol"] for r in filtered.value()] == ["BTCUSDT"]
    assert filtered.value()[0]["avgTradeValue"] == 10000.0
    assert filtered.value()[0]["quoteVolume"] == "1000000"
    assert filtered.value()[0]["isTradFi"] is False
    # LLM can no longer pass the threshold: unknown argument rejected.
    rejected = await execute("get_tradable_symbols", {"minAvgTradeValue": 1}, ctx)
    assert rejected.success is False
    # Config 0 disables the filter.
    ctx.deps.min_avg_trade_value_usd = 0
    unfiltered = await execute("get_tradable_symbols", {}, ctx)
    assert [r["symbol"] for r in unfiltered.value()] == [
        "BTCUSDT",
        "ETHUSDT",
    ]


@pytest.mark.asyncio
async def test_tradable_symbols_tradfi_toggle() -> None:
    class MixedExchange(FakeBinance):
        async def get_ticker_24hr(
            self, symbol: str | None = None
        ) -> list[dict[str, object]] | dict[str, object]:
            return [
                {"symbol": "BTCUSDT", "quoteVolume": "1000000", "count": 100},
                {"symbol": "AAPLUSDT", "quoteVolume": "500000", "count": 100},
            ]

    exchange = MixedExchange()
    exchange.tradable_symbols = ["BTCUSDT", "AAPLUSDT"]
    exchange.tradfi_symbols = ["AAPLUSDT"]
    ctx, _ = _ctx(exchange)
    assert ctx.deps.tradfi_enabled is True
    enabled = await execute("get_tradable_symbols", {}, ctx)
    assert [r["symbol"] for r in enabled.value()] == ["BTCUSDT", "AAPLUSDT"]
    assert enabled.value()[1]["isTradFi"] is True
    ctx.deps.tradfi_enabled = False
    disabled = await execute("get_tradable_symbols", {}, ctx)
    assert [r["symbol"] for r in disabled.value()] == ["BTCUSDT"]


@pytest.mark.asyncio
async def test_account_reads() -> None:
    ctx, _ = _ctx()
    bal = await execute("get_balance", {}, ctx)
    assert bal.success is True
    assert bal.value()["totalWalletBalance"] == "1000"
    assert bal.value()["availableBalance"] == "1000"
    assert (await execute("get_balance", {"asset": "USDT"}, ctx)).success is False
    fee = await execute("get_commission", {"symbol": "BTCUSDT"}, ctx)
    assert fee.success is True
    assert fee.value()["symbol"] == "BTCUSDT"
    assert fee.value()["takerCommissionRate"] == "0.000500"
    assert (await execute("get_commission", {}, ctx)).success is False
    assert (await execute("get_position_mode", {}, ctx)).success is True
    cfg = await execute("get_symbol_config", {"symbol": "BTCUSDT"}, ctx)
    assert cfg.success is True
    assert (await execute("get_symbol_config", {"symbol": ""}, ctx)).success is False
    assert (await execute("get_leverage_bracket", {}, ctx)).success is True
    assert (await execute("get_leverage_bracket", {"symbol": ""}, ctx)).success is False


@pytest.mark.asyncio
async def test_place_order_derives_reduce_only_and_id() -> None:
    ctx, exchange = _ctx()
    exchange.positions = [{"symbol": "BTCUSDT", "positionAmt": "1.5"}]
    result = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": "0.0001"},
        ctx,
    )
    assert result.success is True
    assert exchange.last_order_kwargs["reduce_only"] is True
    assert exchange.last_order_kwargs["position_side"] == "BOTH"
    assert str(exchange.last_order_kwargs["client_order_id"]).startswith("s-trace123")
    # opening order is not reduce-only
    exchange.positions = []
    ctx2, exchange2 = _ctx(exchange)
    await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "0.0001"},
        ctx2,
    )
    assert exchange2.last_order_kwargs["reduce_only"] is False
    bad = await execute(
        "place_order", {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET"}, ctx2
    )
    assert bad.success is False


@pytest.mark.asyncio
async def test_hedge_mode_requires_position_side() -> None:
    exchange = FakeBinance()
    exchange.position_mode = {"dualSidePosition": True}
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionSide": "LONG", "positionAmt": "1"}
    ]
    ctx, _ = _ctx(exchange)
    missing = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": "0.0001"},
        ctx,
    )
    assert missing.success is False
    ok_result = await execute(
        "place_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "MARKET",
            "quantity": "0.0001",
            "positionSide": "LONG",
        },
        ctx,
    )
    assert ok_result.success is True
    assert exchange.last_order_kwargs["position_side"] == "LONG"


@pytest.mark.asyncio
async def test_place_order_rejects_bad_qty_price() -> None:
    ctx, _ = _ctx()
    zero_qty = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "0"},
        ctx,
    )
    assert zero_qty.success is False
    assert "greater than zero" in (zero_qty.error or "")
    neg_qty = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "-0.001"},
        ctx,
    )
    assert neg_qty.success is False
    assert "VALIDATION_ERROR" in (neg_qty.error or "")
    zero_price = await execute(
        "place_order",
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "LIMIT",
            "quantity": "0.0001",
            "price": "0",
        },
        ctx,
    )
    assert zero_price.success is False
    assert "greater than zero" in (zero_price.error or "")


@pytest.mark.asyncio
async def test_place_order_coerces_numeric_qty_and_echoes_id() -> None:
    ctx, exchange = _ctx()
    result = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": 0.0001},
        ctx,
    )
    assert result.success is True
    assert (
        result.value()["clientOrderId"] == exchange.last_order_kwargs["client_order_id"]
    )
    # Unknown args (e.g. reduceOnly) are rejected instead of silently ignored.
    smuggled = await execute(
        "place_order",
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "MARKET",
            "quantity": "0.0001",
            "reduceOnly": True,
        },
        ctx,
    )
    assert smuggled.success is False
    assert "Unknown tool argument" in (smuggled.error or "")


@pytest.mark.asyncio
async def test_place_order_one_way_rejects_hedge_side() -> None:
    ctx, _ = _ctx()  # FakeBinance defaults to one-way mode
    result = await execute(
        "place_order",
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "MARKET",
            "quantity": "0.0001",
            "positionSide": "LONG",
        },
        ctx,
    )
    assert result.success is False
    assert "ONE_WAY" in (result.error or "")


@pytest.mark.asyncio
async def test_place_order_auto_arms_stop_on_open() -> None:
    ctx, exchange = _ctx()
    exchange.set_klines("BTCUSDT", "1h", _klines())
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionAmt": "0.5", "entryPrice": "50000"}
    ]
    result = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "0.0001"},
        ctx,
    )
    assert result.success is True
    note = result.value()["auto_stop"]
    assert note["status"] == "placed"
    assert len(exchange.algos) == 1
    algo = exchange.algos[0]
    assert algo["side"] == "SELL" and algo["close_position"] is True
    assert Decimal(algo["triggerPrice"]) < Decimal("50000")
    assert Decimal(note["triggerPrice"]) == Decimal(algo["triggerPrice"])


@pytest.mark.asyncio
async def test_place_order_skips_auto_stop_without_position() -> None:
    ctx, exchange = _ctx()
    result = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "0.0001"},
        ctx,
    )
    assert result.success is True
    assert "auto_stop" not in result.value()
    assert exchange.algos == []


@pytest.mark.asyncio
async def test_place_order_skips_auto_stop_on_close() -> None:
    ctx, exchange = _ctx()
    exchange.set_klines("BTCUSDT", "1h", _klines())
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionAmt": "1.5", "entryPrice": "50000"}
    ]
    result = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": "0.0001"},
        ctx,
    )
    assert result.success is True
    assert exchange.last_order_kwargs["reduce_only"] is True
    assert "auto_stop" not in result.value()
    assert exchange.algos == []


@pytest.mark.asyncio
async def test_place_order_keeps_existing_stop() -> None:
    ctx, exchange = _ctx()
    exchange.set_klines("BTCUSDT", "1h", _klines())
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionAmt": "0.5", "entryPrice": "50000"}
    ]
    exchange.algos = [
        {
            "algoId": 1,
            "symbol": "BTCUSDT",
            "side": "SELL",
            "orderType": "STOP_MARKET",
            "close_position": True,
            "closePosition": True,
            "triggerPrice": "49000",
            "trigger_price": "49000",
            "quantity": "0.0",
        }
    ]
    result = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "0.0001"},
        ctx,
    )
    assert result.success is True
    assert result.value()["auto_stop"]["status"] == "kept"
    assert len(exchange.algos) == 1
    assert exchange.algos[0]["triggerPrice"] == "49000"


@pytest.mark.asyncio
async def test_place_order_auto_stop_fails_open_without_atr() -> None:
    ctx, exchange = _ctx()  # no klines: ATR unavailable
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionAmt": "-0.5", "entryPrice": "50000"}
    ]
    result = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": "0.0001"},
        ctx,
    )
    assert result.success is True
    note = result.value()["auto_stop"]
    assert note["status"] == "failed" and "manually" in note["detail"]
    assert exchange.algos == []


@pytest.mark.asyncio
async def test_hedge_close_is_reduce_only_and_skips_auto_stop() -> None:
    exchange = FakeBinance()
    exchange.position_mode = {"dualSidePosition": True}
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionSide": "LONG", "positionAmt": "1"}
    ]
    ctx, _ = _ctx(exchange)
    result = await execute(
        "place_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "MARKET",
            "quantity": "0.0001",
            "positionSide": "LONG",
        },
        ctx,
    )
    assert result.success is True
    assert exchange.last_order_kwargs["reduce_only"] is True
    assert "auto_stop" not in result.value()


@pytest.mark.asyncio
async def test_hedge_open_auto_arms_stop() -> None:
    exchange = FakeBinance()
    exchange.position_mode = {"dualSidePosition": True}
    exchange.set_klines("BTCUSDT", "1h", _klines())
    exchange.positions = [
        {
            "symbol": "BTCUSDT",
            "positionSide": "LONG",
            "positionAmt": "0.5",
            "entryPrice": "50000",
        }
    ]
    ctx, _ = _ctx(exchange)
    result = await execute(
        "place_order",
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "MARKET",
            "quantity": "0.0001",
            "positionSide": "LONG",
        },
        ctx,
    )
    assert result.success is True
    assert exchange.last_order_kwargs["reduce_only"] is None
    assert result.value()["auto_stop"]["status"] == "placed"
    assert len(exchange.algos) == 1
    assert exchange.algos[0]["side"] == "SELL"


@pytest.mark.asyncio
async def test_history_tools_read_store() -> None:
    trades = [
        {
            "symbol": "BTCUSDT",
            "direction": "LONG",
            "entry_price": "50000",
            "close_status": "OPEN",
        }
    ]
    orders = [{"orderId": 7, "symbol": "BTCUSDT", "status": "FILLED"}]
    ctx, _ = _ctx(history=FakeHistory(trades=trades, orders=orders))
    got_trades = await execute("get_trade_history", {"symbol": "BTCUSDT"}, ctx)
    assert got_trades.success is True and got_trades.value() == trades
    got_orders = await execute(
        "get_order_history", {"symbol": "btcusdt", "limit": 5}, ctx
    )
    assert got_orders.success is True and got_orders.value() == orders
    assert ctx.deps.history.calls == [
        ("trades", "BTCUSDT", "ALL", 20),
        ("orders", "BTCUSDT", 5),
    ]
    assert (
        await execute("get_trade_history", {"status": "BOGUS"}, ctx)
    ).success is False
    assert (await execute("get_order_history", {"symbol": " "}, ctx)).success is False


@pytest.mark.asyncio
async def test_history_tools_fail_without_store() -> None:
    ctx, _ = _ctx()
    missing = await execute("get_trade_history", {}, ctx)
    assert missing.success is False and "unavailable" in (missing.error or "")
    assert (await execute("get_order_history", {}, ctx)).success is False


@pytest.mark.asyncio
async def test_protective_order_and_4130_hint() -> None:
    ctx, exchange = _ctx()
    first = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "90000",
            "closePosition": True,
        },
        ctx,
    )
    assert first.success is True
    second = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "89000",
            "closePosition": True,
        },
        ctx,
    )
    # Whole-position duplicate is replaced in place, not bounced.
    assert second.success is True
    assert second.value()["replaced"] is True
    assert len(exchange.algos) == 1
    assert exchange.algos[0]["trigger_price"] == "89000"
    # Whole STOP and whole TAKE_PROFIT coexist per side.
    tp_whole = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "TAKE_PROFIT",
            "triggerPrice": "110000",
            "closePosition": True,
        },
        ctx,
    )
    assert tp_whole.success is True
    assert tp_whole.value()["replaced"] is True
    assert len(exchange.algos) == 2
    # Moving the STOP leaves the live TAKE_PROFIT untouched.
    third = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "88000",
            "closePosition": True,
        },
        ctx,
    )
    assert third.success is True
    assert len(exchange.algos) == 2
    types = sorted(a["orderType"] for a in exchange.algos)
    assert types == ["STOP_MARKET", "TAKE_PROFIT_MARKET"]
    # Identical trigger is a no-op: no cancel, no new order (no churn).
    same = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "88000",
            "closePosition": True,
        },
        ctx,
    )
    assert same.success is True
    assert same.value()["replaced"] is False
    # Partial protection is budgeted against the live long position.
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "0.01"}
    ]
    # Identical partial (trigger, quantity) is also a no-op, not a stack.
    partial_one = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "80000",
            "quantity": "0.001",
            "closePosition": False,
        },
        ctx,
    )
    assert partial_one.success is True
    assert partial_one.value()["replaced"] is True
    assert len(exchange.algos) == 3
    # One-way partials carry reduceOnly=true; whole-position orders omit it.
    assert exchange.last_algo_kwargs["reduce_only"] is True
    partial_two = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "80000",
            "quantity": "0.001",
            "closePosition": False,
        },
        ctx,
    )
    assert partial_two.success is True
    assert partial_two.value()["replaced"] is False
    assert len(exchange.algos) == 3
    # Different quantity at the same trigger replaces the slot.
    partial_three = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "80000",
            "quantity": "0.002",
            "closePosition": False,
        },
        ctx,
    )
    assert partial_three.success is True
    assert partial_three.value()["replaced"] is True
    assert len(exchange.algos) == 3
    assert exchange.algos[2]["quantity"] == "0.002"
    # Different type coexists: STOP and TAKE_PROFIT are separate slots.
    tp_level = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "TAKE_PROFIT",
            "triggerPrice": "80000",
            "quantity": "0.002",
            "closePosition": False,
        },
        ctx,
    )
    assert tp_level.success is True
    assert len(exchange.algos) == 4
    # Stacked partials beyond the 0.01 position are rejected, not flipped.
    over = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "79000",
            "quantity": "0.008",
            "closePosition": False,
        },
        ctx,
    )
    assert over.success is False
    assert "exceeds" in (over.error or "") and "position" in (over.error or "")
    assert len(exchange.algos) == 4
    cancelled = await execute("cancel_protective_order", {"symbol": "BTCUSDT"}, ctx)
    assert cancelled.success is True
    assert cancelled.value()["cancelled"] == [102, 103, 105, 106]
    lev = await execute("set_leverage", {"symbol": "BTCUSDT", "leverage": 3}, ctx)
    assert lev.success is True
    margin = await execute(
        "set_margin_type", {"symbol": "BTCUSDT", "marginType": "ISOLATED"}, ctx
    )
    assert margin.success is True


@pytest.mark.asyncio
async def test_protective_order_boolean_and_defaults() -> None:
    ctx, exchange = _ctx()
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "1"}
    ]
    # Legacy string "true" is rejected: must be boolean true/false.
    legacy = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "90000",
            "closePosition": "true",
        },
        ctx,
    )
    assert legacy.success is False and "boolean" in (legacy.error or "")
    # Omitted closePosition + omitted quantity -> whole-position close.
    default_whole = await execute(
        "place_protective_order",
        {"symbol": "BTCUSDT", "side": "SELL", "type": "STOP", "triggerPrice": "90000"},
        ctx,
    )
    assert default_whole.success is True
    assert exchange.last_algo_kwargs["close_position"] is True
    assert exchange.last_algo_kwargs["reduce_only"] is None
    # Omitted closePosition + quantity -> partial close inferred.
    ctx2, exchange2 = _ctx()
    exchange2.positions = [
        {"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "1"}
    ]
    inferred = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "TAKE_PROFIT",
            "triggerPrice": "110000",
            "quantity": "0.001",
        },
        ctx2,
    )
    assert inferred.success is True
    assert exchange2.last_algo_kwargs["close_position"] is False
    # Explicit false without quantity fails instead of silently flipping to true.
    missing_qty = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "90000",
            "closePosition": False,
        },
        ctx2,
    )
    assert missing_qty.success is False
    assert "quantity is required" in (missing_qty.error or "")
    # Explicit true with quantity fails.
    conflict = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "90000",
            "closePosition": True,
            "quantity": "0.001",
        },
        ctx2,
    )
    assert conflict.success is False
    assert "must be omitted" in (conflict.error or "")
    # Bad trigger fails fast with structured code.
    bad_trigger = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "-1",
            "closePosition": True,
        },
        ctx2,
    )
    assert bad_trigger.success is False
    assert "VALIDATION_ERROR" in (bad_trigger.error or "")


@pytest.mark.asyncio
async def test_get_protective_orders_lists_symbol_and_all() -> None:
    ctx, exchange = _ctx()
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "1"}
    ]
    placed = await execute(
        "place_protective_order",
        {"symbol": "BTCUSDT", "side": "SELL", "type": "STOP", "triggerPrice": "90000"},
        ctx,
    )
    assert placed.success is True
    listed = await execute("get_protective_orders", {"symbol": "BTCUSDT"}, ctx)
    assert listed.success is True
    assert len(listed.value()) == 1
    all_rows = await execute("get_protective_orders", {}, ctx)
    assert all_rows.success is True
    bad = await execute("get_protective_orders", {"symbol": " "}, ctx)
    assert bad.success is False


@pytest.mark.asyncio
async def test_protective_order_hedge_requires_position_side() -> None:
    exchange = FakeBinance()
    exchange.position_mode = {"dualSidePosition": True}
    exchange.positions = []
    ctx, _ = _ctx(exchange)
    missing = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "90000",
            "closePosition": True,
        },
        ctx,
    )
    assert missing.success is False
    assert "positionSide" in (missing.error or "")


@pytest.mark.asyncio
async def test_protective_order_quantity_coercion() -> None:
    ctx, exchange = _ctx()
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "1"}
    ]
    num = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "90000",
            "quantity": 0.001,
        },
        ctx,
    )
    assert num.success is True
    zero = await execute(
        "place_protective_order",
        {
            "symbol": "BTCUSDT",
            "side": "SELL",
            "type": "STOP",
            "triggerPrice": "90000",
            "quantity": "0",
            "closePosition": False,
        },
        ctx,
    )
    assert zero.success is False
    assert "greater than zero" in (zero.error or "")


@pytest.mark.asyncio
async def test_order_query_cancel_modify() -> None:
    ctx, exchange = _ctx()
    placed = await execute(
        "place_order",
        {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "type": "LIMIT",
            "quantity": "0.0001",
            "price": "90000",
        },
        ctx,
    )
    order_id = placed.value()["orderId"]
    assert (
        await execute("query_order", {"symbol": "BTCUSDT", "orderId": order_id}, ctx)
    ).success is True
    assert (await execute("query_order", {"symbol": "BTCUSDT"}, ctx)).success is False
    bad_oid = await execute("query_order", {"symbol": "BTCUSDT", "orderId": "abc"}, ctx)
    assert bad_oid.success is False
    assert "orderId" in (bad_oid.error or "")
    assert (
        await execute(
            "modify_order",
            {
                "symbol": "BTCUSDT",
                "orderId": order_id,
                "side": "BUY",
                "quantity": "0.0001",
                "price": "89000",
            },
            ctx,
        )
    ).success is True
    assert (
        await execute("cancel_order", {"symbol": "BTCUSDT", "orderId": order_id}, ctx)
    ).success is True
    assert (await execute("get_open_orders", {}, ctx)).success is True
    assert (await execute("get_position", {"symbol": "BTCUSDT"}, ctx)).success is True
    assert (await execute("get_position", {"symbol": " "}, ctx)).success is False
    assert (await execute("get_open_orders", {"symbol": ""}, ctx)).success is False


def _risk_ctx(
    exchange: FakeBinance,
    **risk_kwargs: object,
) -> tuple[ToolContext, FakeBinance]:
    from sirius.core.risk import RiskConfig

    ctx, exchange_out = _ctx(exchange)
    ctx.deps.risk = RiskConfig(**risk_kwargs)  # type: ignore[arg-type]
    return ctx, exchange_out


@pytest.mark.asyncio
async def test_risk_rejects_big_leverage_margin_notional() -> None:
    exchange = FakeBinance()
    ctx, _ = _risk_ctx(exchange)
    too_big = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "1"},
        ctx,
    )
    assert too_big.success is False
    assert "ORDER_NOTIONAL_EXCEEDED" in (too_big.error or "")

    over_lev = await execute("set_leverage", {"symbol": "BTCUSDT", "leverage": 11}, ctx)
    assert over_lev.success is False
    assert "LEVERAGE_LIMIT_EXCEEDED" in (over_lev.error or "")

    exchange.symbol_configs["BTCUSDT"] = {"leverage": 5, "marginType": "CROSSED"}
    wrong_margin = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "0.0001"},
        ctx,
    )
    assert wrong_margin.success is False
    assert "MARGIN_TYPE_MISMATCH" in (wrong_margin.error or "")

    exchange.symbol_configs["BTCUSDT"] = {"leverage": 20, "marginType": "ISOLATED"}
    bad_state = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "0.0001"},
        ctx,
    )
    assert bad_state.success is False
    assert "LEVERAGE_LIMIT_EXCEEDED" in (bad_state.error or "")


@pytest.mark.asyncio
async def test_risk_config_drives_caps() -> None:
    from decimal import Decimal

    exchange = FakeBinance()
    ctx, _ = _risk_ctx(exchange, max_order_pct=Decimal("1"))
    ok_result = await execute(
        "place_order",
        {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "0.01"},
        ctx,
    )
    assert ok_result.success is True
