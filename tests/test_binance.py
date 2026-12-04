# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Tests for rate_limiter and infra.binance.rest (Fake SDK, no network)."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from sirius.core.config import BinanceConfig
from sirius.infra.binance.rate_limiter import RateLimiter
from sirius.infra.binance.rest import BinanceFuturesRestClient


def _binance_config() -> BinanceConfig:
    return BinanceConfig(api_key="k", api_secret="s")


class FakeResponse:
    def __init__(self, value: object, headers: dict[str, str] | None = None) -> None:
        self.value = value
        self.headers = headers or {}

    def data(self) -> object:
        return self.value


def _filters() -> list[dict[str, Any]]:
    return [
        {
            "filterType": "LOT_SIZE",
            "stepSize": "0.001",
            "minQty": "0.001",
            "maxQty": "1000",
        },
        {
            "filterType": "PRICE_FILTER",
            "tickSize": "0.1",
            "minPrice": "0.1",
            "maxPrice": "1000000",
        },
    ]


class FakeRestApi:
    def __init__(self) -> None:
        self.order_kwargs: dict[str, Any] | None = None
        self.algo_kwargs: dict[str, Any] | None = None

    def exchange_information(self) -> FakeResponse:
        return FakeResponse(
            {
                "symbols": [
                    {
                        "symbol": "BTCUSDT",
                        "status": "TRADING",
                        "contractType": "PERPETUAL",
                        "quoteAsset": "USDT",
                        "filters": _filters(),
                    }
                ]
            }
        )

    def kline_candlestick_data(
        self,
        symbol: str,
        interval: object,
        start_time: object,
        end_time: object,
        limit: object,
    ) -> FakeResponse:
        assert symbol == "BTCUSDT"
        return FakeResponse([])

    def new_order(self, **kwargs: Any) -> FakeResponse:
        self.order_kwargs = kwargs
        return FakeResponse({"orderId": 1})

    def new_algo_order(self, **kwargs: Any) -> FakeResponse:
        self.algo_kwargs = kwargs
        return FakeResponse({"algoId": 2})

    def modify_order(self, **kwargs: Any) -> FakeResponse:
        self.order_kwargs = kwargs
        return FakeResponse({"orderId": 3})


def _client(api: FakeRestApi) -> BinanceFuturesRestClient:
    return BinanceFuturesRestClient(
        _binance_config(), sdk_client=SimpleNamespace(rest_api=api)
    )


@pytest.mark.asyncio
async def test_limiter_burst_then_waits() -> None:
    limiter = RateLimiter(capacity=2.0, refill_per_second=10.0)
    await limiter.acquire(2.0)
    started = time.monotonic()
    await limiter.acquire(1.0)
    assert time.monotonic() - started >= 0.09


@pytest.mark.asyncio
async def test_limiter_rejects_bad_weights() -> None:
    limiter = RateLimiter()
    with pytest.raises(ValueError):
        await limiter.acquire(0)
    with pytest.raises(ValueError):
        await limiter.acquire(7000)


@pytest.mark.asyncio
async def test_limiter_calibrate_adopts_server_truth() -> None:
    limiter = RateLimiter(capacity=100.0, refill_per_second=100.0)
    await limiter.acquire(10.0)
    assert limiter.available() == pytest.approx(90.0, abs=1.0)
    limiter.calibrate(60)  # server says 60 used -> adopt higher figure
    assert limiter.available() == pytest.approx(40.0, abs=1.0)
    limiter.calibrate(5)  # lower figure never restores budget
    assert limiter.available() <= 41.0
    limiter.calibrate(None)


@pytest.mark.asyncio
async def test_klines_weight_by_limit() -> None:
    api = FakeRestApi()
    client = _client(api)
    await client.exchange_info()  # warm symbol cache (weight 20, excluded below)
    before = client._limiter.available()
    await client.klines("BTCUSDT", "1h", limit=100)
    assert before - client._limiter.available() == pytest.approx(2.0, abs=1.0)
    mid = client._limiter.available()
    await client.klines("BTCUSDT", "1h", limit=1000)
    assert mid - client._limiter.available() == pytest.approx(5.0, abs=1.0)
    light = client._limiter.available()
    await client.klines("BTCUSDT", "1h", limit=50)
    assert light - client._limiter.available() == pytest.approx(1.0, abs=1.0)


@pytest.mark.asyncio
async def test_place_order_id_passthrough_and_validation() -> None:
    api = FakeRestApi()
    client = _client(api)
    await client.place_order(
        symbol="BTCUSDT",
        side="BUY",
        type="MARKET",
        quantity="0.005",
        client_order_id="s-abc123-1",
    )
    assert api.order_kwargs is not None
    assert api.order_kwargs["new_client_order_id"] == "s-abc123-1"
    with pytest.raises(ValueError, match="clientOrderId"):
        await client.place_order(
            symbol="BTCUSDT",
            side="BUY",
            type="MARKET",
            quantity="0.005",
            client_order_id="bad id!",
        )


@pytest.mark.asyncio
async def test_algo_order_id_passthrough() -> None:
    api = FakeRestApi()
    client = _client(api)
    await client.new_algo_order(
        symbol="BTCUSDT",
        side="SELL",
        type="STOP_MARKET",
        trigger_price="90000",
        close_position=True,
        position_side="BOTH",
        client_algo_id="s-abc123-2",
    )
    assert api.algo_kwargs is not None
    assert api.algo_kwargs["client_algo_id"] == "s-abc123-2"


@pytest.mark.asyncio
async def test_algo_order_aligns_trigger_and_quantity() -> None:
    api = FakeRestApi()
    client = _client(api)
    await client.new_algo_order(
        symbol="BTCUSDT",
        side="SELL",
        type="STOP_MARKET",
        trigger_price="90000.05",
        close_position=True,
        position_side="BOTH",
        client_algo_id="s-abc123-2",
    )
    assert api.algo_kwargs is not None
    assert api.algo_kwargs["trigger_price"] == 90000.0
    await client.new_algo_order(
        symbol="BTCUSDT",
        side="SELL",
        type="TAKE_PROFIT_MARKET",
        trigger_price="110000",
        close_position=False,
        quantity="0.0019",
        position_side="BOTH",
    )
    assert api.algo_kwargs is not None
    assert api.algo_kwargs["quantity"] == pytest.approx(0.001)


@pytest.mark.asyncio
async def test_modify_order_aligns_quantity_and_price() -> None:
    api = FakeRestApi()
    client = _client(api)
    await client.modify_order(
        symbol="BTCUSDT",
        order_id=1,
        side="BUY",
        quantity="0.0019",
        price="90000.05",
    )
    assert api.order_kwargs is not None
    assert api.order_kwargs["quantity"] == "0.001"
    assert api.order_kwargs["price"] == "90000.0"


@pytest.mark.asyncio
async def test_unknown_symbol_suggests() -> None:
    client = _client(FakeRestApi())
    with pytest.raises(ValueError, match="get_tradable_symbols"):
        await client.klines("PEPEUSDT", "1h", limit=10)
