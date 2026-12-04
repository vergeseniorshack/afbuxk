# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Tests for the WS user-data stream and protection watcher (no network)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fake_binance import FakeBinance

from sirius.application.protection import ProtectionWatcher
from sirius.core.config import BinanceConfig
from sirius.infra.binance import user_stream
from sirius.infra.binance.user_stream import UserDataStream, extract_symbols
from sirius.notify.base import FakeNotifier, Level
from sirius.tools import IdGenerator, ToolDeps
from sirius.tools.kline_cache import KlineCache


def _klines(n: int = 200) -> list[list[object]]:
    return [
        [i, c - 1, c + 1, c - 2, c, 10.0] for i, c in enumerate(range(100, 100 + n))
    ]


def _fill(symbol: str, status: str = "FILLED") -> str:
    return json.dumps({"e": "ORDER_TRADE_UPDATE", "o": {"s": symbol, "X": status}})


def _account(rows: list[dict[str, Any]]) -> str:
    return json.dumps({"e": "ACCOUNT_UPDATE", "a": {"P": rows}})


def test_extract_symbols_from_fills_and_positions() -> None:
    assert extract_symbols(json.loads(_fill("BTCUSDT"))) == {"BTCUSDT"}
    assert extract_symbols(json.loads(_fill("ETHUSDT", "PARTIALLY_FILLED"))) == {
        "ETHUSDT"
    }
    assert extract_symbols(json.loads(_fill("BTCUSDT", "NEW"))) == set()
    assert extract_symbols(json.loads(_fill("BTCUSDT", "CANCELED"))) == set()
    assert extract_symbols(
        json.loads(
            _account(
                [
                    {"s": "BTCUSDT", "pa": "0.5"},
                    {"s": "ETHUSDT", "pa": "0"},
                    {"s": "SOLUSDT", "pa": "-1.2"},
                ]
            )
        )
    ) == {"BTCUSDT", "SOLUSDT"}
    assert extract_symbols({}) == set()
    assert extract_symbols(None) == set()
    assert extract_symbols("garbage") == set()
    assert extract_symbols({"e": "ORDER_TRADE_UPDATE"}) == set()


class FakeWs:
    """Scriptable websocket connection (messages then an optional error)."""

    def __init__(self, messages: list[str], exc: BaseException | None = None) -> None:
        self._messages = list(messages)
        self._exc = exc

    async def __aenter__(self) -> FakeWs:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    def __aiter__(self) -> FakeWs:
        return self

    async def __anext__(self) -> str:
        if self._messages:
            return self._messages.pop(0)
        if self._exc is not None:
            raise self._exc
        raise StopAsyncIteration

    async def recv(self) -> str:
        try:
            return await self.__anext__()
        except StopAsyncIteration:
            raise RuntimeError("fake stream closed")


class FakeHttpResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return json.dumps(self._payload).encode()

    def __enter__(self) -> FakeHttpResponse:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _config() -> BinanceConfig:
    return BinanceConfig(
        api_key="k",
        api_secret="s",
        reconnect_delay_ms=0,
    )


def _patch_http(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    methods: list[str] = []

    def fake_urlopen(request: Any, timeout: float | None = None) -> FakeHttpResponse:
        _ = timeout
        methods.append(request.get_method())
        return FakeHttpResponse({"listenKey": "KEY123"})

    monkeypatch.setattr(user_stream, "urlopen", fake_urlopen)
    return methods


def _deps(exchange: FakeBinance) -> ToolDeps:
    async def fetch(symbol: str, interval: str, limit: int) -> Any:
        return await exchange.klines(symbol, interval, limit)

    return ToolDeps(client=exchange, cache=KlineCache(fetch), ids=IdGenerator())


@pytest.mark.asyncio
async def test_stream_dispatches_symbols_and_resyncs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    methods = _patch_http(monkeypatch)
    seen: list[set[str]] = []
    resyncs = 0
    stop = asyncio.Event()

    async def on_symbols(symbols: set[str]) -> None:
        seen.append(set(symbols))

    async def on_resync() -> None:
        nonlocal resyncs
        resyncs += 1
        if resyncs >= 2:
            stop.set()

    stream = UserDataStream(
        _config(),
        on_symbols,
        on_resync,
        connect=lambda url: FakeWs([_fill("BTCUSDT"), "not-json"]),
        keepalive_s=60.0,
    )
    await stream.run(stop)
    assert {"BTCUSDT"} in seen
    assert resyncs >= 2
    assert "POST" in methods and "DELETE" in methods


@pytest.mark.asyncio
async def test_stream_dispatches_order_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_http(monkeypatch)
    got: list[Any] = []
    stop = asyncio.Event()

    async def on_symbols(symbols: set[str]) -> None:
        _ = symbols

    async def on_event(events: Any) -> None:
        got.extend(events)
        stop.set()

    full_fill = json.dumps(
        {
            "e": "ORDER_TRADE_UPDATE",
            "o": {"s": "BTCUSDT", "S": "BUY", "X": "FILLED", "i": 1},
        }
    )
    stream = UserDataStream(
        _config(),
        on_symbols,
        None,
        connect=lambda url: FakeWs([full_fill]),
        keepalive_s=60.0,
        on_event=on_event,
    )
    await stream.run(stop)
    assert len(got) == 1 and got[0].kind == "fill"
    assert got[0].symbol == "BTCUSDT"


@pytest.mark.asyncio
async def test_stream_reconnects_after_drop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_http(monkeypatch)
    calls = 0
    stop = asyncio.Event()

    def factory(url: str) -> FakeWs:
        nonlocal calls
        _ = url
        calls += 1
        if calls >= 2:
            stop.set()
        return FakeWs([], exc=RuntimeError("boom"))

    stream = UserDataStream(
        _config(), lambda symbols: asyncio.sleep(0), None, connect=factory
    )
    await stream.run(stop)
    assert calls >= 2


@pytest.mark.asyncio
async def test_watcher_places_missing_stop_and_notifies() -> None:
    exchange = FakeBinance()
    exchange.set_klines("BTCUSDT", "1h", _klines())
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionAmt": "0.5", "entryPrice": "50000"}
    ]
    notifier = FakeNotifier()
    watcher = ProtectionWatcher(
        config=_config(), deps=_deps(exchange), notifier=notifier, cooldown_s=0
    )
    await watcher.handle_symbols({"BTCUSDT"})
    assert len(exchange.algos) == 1
    assert exchange.algos[0]["side"] == "SELL"
    assert [n.level for n in notifier.sent] == [Level.INFO]
    assert "BTCUSDT" in notifier.sent[0].title


@pytest.mark.asyncio
async def test_watcher_keeps_covered_and_warns_on_gap() -> None:
    exchange = FakeBinance()
    exchange.set_klines("BTCUSDT", "1h", _klines())
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionAmt": "0.5", "entryPrice": "50000"}
    ]
    exchange.algos = [
        {
            "algoId": 9,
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
    notifier = FakeNotifier()
    watcher = ProtectionWatcher(
        config=_config(), deps=_deps(exchange), notifier=notifier, cooldown_s=0
    )
    await watcher.handle_symbols({"BTCUSDT"})
    assert len(exchange.algos) == 1  # kept, not replaced
    assert notifier.sent == []
    # No klines -> ATR unavailable -> WARN, position stays uncovered.
    bare = FakeBinance()
    bare.positions = [{"symbol": "ETHUSDT", "positionAmt": "-1", "entryPrice": "3000"}]
    watcher2 = ProtectionWatcher(
        config=_config(),
        deps=_deps(bare),
        notifier=notifier,
        cooldown_s=0,
    )
    await watcher2.handle_symbols({"ETHUSDT"})
    assert bare.algos == []
    assert [n.level for n in notifier.sent] == [Level.WARN]


@pytest.mark.asyncio
async def test_watcher_sweep_covers_startup_positions() -> None:
    exchange = FakeBinance()
    exchange.set_klines("BTCUSDT", "1h", _klines())
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionAmt": "0.5", "entryPrice": "50000"},
        {"symbol": "ETHUSDT", "positionAmt": "0"},
    ]
    watcher = ProtectionWatcher(
        config=_config(),
        deps=_deps(exchange),
        notifier=FakeNotifier(),
        cooldown_s=0,
    )
    await watcher.sweep_all()
    assert len(exchange.algos) == 1
    assert exchange.algos[0]["symbol"] == "BTCUSDT"


@pytest.mark.asyncio
async def test_watcher_run_uses_injected_stream() -> None:
    exchange = FakeBinance()
    exchange.set_klines("BTCUSDT", "1h", _klines())
    exchange.positions = [
        {"symbol": "BTCUSDT", "positionAmt": "0.5", "entryPrice": "50000"}
    ]

    class FakeStream:
        def __init__(self) -> None:
            self.ran = False

        async def run(self, stop: asyncio.Event) -> None:
            self.ran = True
            _ = stop

    stream = FakeStream()
    watcher = ProtectionWatcher(
        config=_config(),
        deps=_deps(exchange),
        notifier=FakeNotifier(),
        stream=stream,
        cooldown_s=0,
    )
    await watcher.run(asyncio.Event())
    assert stream.ran is True
    assert len(exchange.algos) == 1  # initial sweep protected the startup position


def _order_msg(order: dict[str, Any]) -> dict[str, Any]:
    return {"e": "ORDER_TRADE_UPDATE", "o": order}


def test_extract_order_events_fill_cancel_and_quiet() -> None:
    from sirius.infra.binance.user_stream import extract_order_events

    fill = extract_order_events(
        _order_msg(
            {
                "s": "BTCUSDT",
                "S": "BUY",
                "o": "MARKET",
                "X": "FILLED",
                "i": 123,
                "ap": "67000.5",
                "z": "0.01",
                "ps": "LONG",
            }
        )
    )
    assert len(fill) == 1 and fill[0].kind == "fill"
    assert fill[0].symbol == "BTCUSDT" and fill[0].price == "67000.5"
    assert fill[0].qty == "0.01" and fill[0].order_id == "123"
    # NEW resting orders push 挂单卡; partial fills stay silent (FILLED covers).
    new = extract_order_events(
        _order_msg(
            {
                "s": "BTCUSDT",
                "S": "SELL",
                "o": "LIMIT",
                "X": "NEW",
                "i": 55,
                "p": "68000",
                "q": "0.02",
            }
        )
    )
    assert len(new) == 1 and new[0].kind == "order"
    assert new[0].symbol == "BTCUSDT" and new[0].price == "68000"
    assert new[0].qty == "0.02" and new[0].order_id == "55"
    assert (
        extract_order_events(_order_msg({"s": "BTCUSDT", "X": "PARTIALLY_FILLED"}))
        == []
    )
    cancel = extract_order_events(
        _order_msg({"s": "ETHUSDT", "X": "CANCELED", "i": 7, "o": "LIMIT"})
    )
    assert len(cancel) == 1 and cancel[0].kind == "cancel"
    expired = extract_order_events(_order_msg({"s": "ETHUSDT", "X": "EXPIRED", "i": 8}))
    assert len(expired) == 1 and expired[0].kind == "cancel"
    # ACCOUNT_UPDATE归零 = 平仓；有数量的行不产生事件（走保护路径）。
    close = extract_order_events(
        json.loads(_account([{"s": "SOLUSDT", "pa": "0", "ep": "150.0"}]))
    )
    assert len(close) == 1 and close[0].kind == "close"
    assert close[0].entry_price == "150.0"
    assert (
        extract_order_events(json.loads(_account([{"s": "BTCUSDT", "pa": "0.5"}])))
        == []
    )
    assert extract_order_events({}) == []
    assert extract_order_events(None) == []
    assert extract_order_events("garbage") == []


@pytest.mark.asyncio
async def test_watcher_pushes_new_order_once_per_order() -> None:
    from sirius.infra.binance.user_stream import OrderEvent

    exchange = FakeBinance()
    notifier = FakeNotifier()
    watcher = ProtectionWatcher(
        config=_config(), deps=_deps(exchange), notifier=notifier, cooldown_s=0
    )
    event = OrderEvent(
        kind="order",
        symbol="BTCUSDT",
        side="SELL",
        order_type="LIMIT",
        price="68000",
        qty="0.02",
        order_id="55",
    )
    await watcher.handle_order_events([event])
    await watcher.handle_order_events([event])  # duplicate -> deduped
    assert len(notifier.sent) == 1
    assert notifier.sent[0].level == Level.INFO
    assert "挂单已挂出" in notifier.sent[0].title
    assert "BTCUSDT" in notifier.sent[0].title


@pytest.mark.asyncio
async def test_watcher_pushes_fill_once_per_order() -> None:
    from sirius.infra.binance.user_stream import OrderEvent

    exchange = FakeBinance()
    notifier = FakeNotifier()
    watcher = ProtectionWatcher(
        config=_config(), deps=_deps(exchange), notifier=notifier, cooldown_s=0
    )
    event = OrderEvent(
        kind="fill",
        symbol="BTCUSDT",
        side="BUY",
        position_side="LONG",
        price="67000.5",
        qty="0.01",
        order_id="123",
    )
    await watcher.handle_order_events([event])
    await watcher.handle_order_events([event])  # duplicate -> deduped
    assert len(notifier.sent) == 1
    assert notifier.sent[0].level == Level.INFO
    assert "完全成交" in notifier.sent[0].title
    assert "BTCUSDT" in notifier.sent[0].title


@pytest.mark.asyncio
async def test_watcher_pushes_cancel_and_close() -> None:
    from sirius.infra.binance.user_stream import OrderEvent

    exchange = FakeBinance()
    notifier = FakeNotifier()
    watcher = ProtectionWatcher(
        config=_config(), deps=_deps(exchange), notifier=notifier, cooldown_s=0
    )
    await watcher.handle_order_events(
        [OrderEvent(kind="cancel", symbol="ETHUSDT", status="CANCELED", order_id="7")]
    )
    assert len(notifier.sent) == 1
    assert notifier.sent[0].level == Level.WARN
    assert "挂单已撤" in notifier.sent[0].title
    # Close right after a fill for the same symbol is covered by the fill card.
    await watcher.handle_order_events(
        [
            OrderEvent(
                kind="fill",
                symbol="SOLUSDT",
                side="SELL",
                order_id="9",
            ),
            OrderEvent(kind="close", symbol="SOLUSDT"),
        ]
    )
    titles = [n.title for n in notifier.sent]
    assert sum("持仓已平" in t for t in titles) == 0
    # A standalone close (e.g. externally closed) still pushes once.
    await watcher.handle_order_events([OrderEvent(kind="close", symbol="BNBUSDT")])
    await watcher.handle_order_events([OrderEvent(kind="close", symbol="BNBUSDT")])
    assert sum("持仓已平" in n.title for n in notifier.sent) == 1


@pytest.mark.asyncio
async def test_watcher_prefers_card_channel_when_wired() -> None:
    from sirius.infra.binance.user_stream import OrderEvent

    exchange = FakeBinance()
    notifier = FakeNotifier()
    pushed: list[tuple[dict[str, Any], str]] = []

    async def push_card(
        card: dict[str, Any], level: Any, title: str, body: str, key: str
    ) -> None:
        _ = (level, body, key)
        pushed.append((card, title))

    watcher = ProtectionWatcher(
        config=_config(),
        deps=_deps(exchange),
        notifier=notifier,
        cooldown_s=0,
        push_card=push_card,
    )
    await watcher.handle_order_events(
        [OrderEvent(kind="fill", symbol="BTCUSDT", side="BUY", order_id="1")]
    )
    assert len(pushed) == 1 and notifier.sent == []
    card, title = pushed[0]
    assert card["header"]["template"] == "green"
    assert "完全成交" in title
