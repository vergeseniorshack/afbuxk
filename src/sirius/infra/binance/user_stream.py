# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Binance Futures user-data stream (fill/position events, no LLM).

Listens on ``/ws/<listenKey>`` for ``ORDER_TRADE_UPDATE`` (fills) and
``ACCOUNT_UPDATE`` (position changes). Every fill-affected symbol is handed
to the registered callback; reconnects forever with backoff. The stream
itself never trades: policy lives in
:class:`sirius.application.protection.ProtectionWatcher`.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.request import Request, urlopen

import websockets

from sirius.core.config import BinanceConfig

logger = logging.getLogger(__name__)

KEEPALIVE_S = 1800.0
MAX_BACKOFF_S = 60.0

SymbolHandler = Callable[[set[str]], Awaitable[None]]
ResyncHandler = Callable[[], Awaitable[None]]
OrderEventHandler = Callable[["list[OrderEvent]"], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class OrderEvent:
    """One actionable user-data event (pure data, never raises on access).

    kind is ``"fill"`` (fully filled), ``"order"`` (new resting order),
    ``"cancel"`` (cancelled/expired) or ``"close"`` (position amount back
    to zero via ACCOUNT_UPDATE). Partial fills are intentionally *not*
    emitted: they would spam per-chunk; the final FILLED covers them.
    """

    kind: str
    symbol: str
    side: str = ""
    position_side: str = ""
    order_type: str = ""
    status: str = ""
    price: str = ""
    qty: str = ""
    order_id: str = ""
    entry_price: str = ""


def extract_symbols(message: Any) -> set[str]:
    """Symbols whose position may have changed (pure, never raises)."""
    try:
        return _extract_symbols(message)
    except Exception:
        return set()


def _extract_symbols(message: Any) -> set[str]:
    if not isinstance(message, dict):
        return set()
    kind = message.get("e")
    if kind == "ORDER_TRADE_UPDATE":
        order = message.get("o")
        if not isinstance(order, dict):
            return set()
        if str(order.get("X", "")).strip().upper() not in (
            "FILLED",
            "PARTIALLY_FILLED",
        ):
            return set()
        symbol = str(order.get("s", "")).strip().upper()
        return {symbol} if symbol else set()
    if kind == "ACCOUNT_UPDATE":
        data = message.get("a")
        rows = data.get("P") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return set()
        out: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                amount = Decimal(str(row.get("pa", "0")))
            except (InvalidOperation, ValueError):
                continue
            if amount == 0:
                continue
            symbol = str(row.get("s", "")).strip().upper()
            if symbol:
                out.add(symbol)
        return out
    return set()


def extract_order_events(message: Any) -> list[OrderEvent]:
    """Actionable order events for push (pure, never raises).

    Emits new resting orders, fully-filled orders, cancelled/expired
    orders and position closes (ACCOUNT_UPDATE amount back to zero).
    PARTIALLY_FILLED and heartbeats return [] and stay silent.
    """
    try:
        return _extract_order_events(message)
    except Exception:
        return []


def _text(value: Any) -> str:
    return str(value).strip() if value not in (None, "") else ""


def _extract_order_events(message: Any) -> list[OrderEvent]:
    if not isinstance(message, dict):
        return []
    kind = message.get("e")
    if kind == "ORDER_TRADE_UPDATE":
        order = message.get("o")
        if not isinstance(order, dict):
            return []
        status = _text(order.get("X")).upper()
        symbol = _text(order.get("s")).upper()
        if not symbol:
            return []
        base = {
            "symbol": symbol,
            "side": _text(order.get("S")).upper(),
            "position_side": _text(order.get("ps")).upper(),
            "order_type": _text(order.get("o")).upper(),
            "status": status,
            "order_id": _text(order.get("i")),
        }
        if status == "NEW":
            price = _text(order.get("p")) or _text(order.get("sp"))
            qty = _text(order.get("q"))
            return [OrderEvent(kind="order", price=price, qty=qty, **base)]
        if status == "FILLED":
            price = _text(order.get("ap")) or _text(order.get("L"))
            qty = _text(order.get("z")) or _text(order.get("l"))
            return [OrderEvent(kind="fill", price=price, qty=qty, **base)]
        if status in ("CANCELED", "EXPIRED"):
            price = _text(order.get("p")) or _text(order.get("sp"))
            qty = _text(order.get("q"))
            return [OrderEvent(kind="cancel", price=price, qty=qty, **base)]
        return []
    if kind == "ACCOUNT_UPDATE":
        data = message.get("a")
        rows = data.get("P") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            return []
        out: list[OrderEvent] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = _text(row.get("s")).upper()
            if not symbol:
                continue
            try:
                amount = Decimal(str(row.get("pa", "0")))
            except (InvalidOperation, ValueError):
                continue
            if amount != 0:
                continue
            out.append(
                OrderEvent(
                    kind="close",
                    symbol=symbol,
                    status="CLOSED",
                    entry_price=_text(row.get("ep")),
                )
            )
        return out
    return []


def _http_listen_key(
    method: str, base_url: str, api_key: str, timeout_s: float
) -> str | None:
    """Create/keepalive/delete a user-data listenKey (blocking, threaded)."""
    request = Request(
        base_url.rstrip("/") + "/fapi/v1/listenKey",
        method=method,
        headers={"X-MBX-APIKEY": api_key},
    )
    with urlopen(request, timeout=timeout_s) as response:
        body = json.loads(response.read().decode("utf-8") or "{}")
    if not isinstance(body, dict):
        return None
    key = body.get("listenKey")
    return str(key) if key else None


class UserDataStream:
    """Lifecycle for one user-data stream: key, socket, keepalive, retry."""

    def __init__(
        self,
        config: BinanceConfig,
        on_symbols: SymbolHandler,
        on_resync: ResyncHandler | None = None,
        *,
        connect: Any | None = None,
        keepalive_s: float = KEEPALIVE_S,
        on_event: OrderEventHandler | None = None,
    ) -> None:
        self._config = config
        self._on_symbols = on_symbols
        self._on_resync = on_resync
        self._connect = connect or websockets.connect
        self._keepalive_s = keepalive_s
        self._on_event = on_event
        self._failures = 0

    async def run(self, stop: asyncio.Event) -> None:
        """Connect forever (or until ``stop``); never raises."""
        while not stop.is_set():
            try:
                key = await self._create_key()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._failures += 1
                logger.warning(
                    "user stream listenKey failed failures=%s err=%s",
                    self._failures,
                    exc,
                )
                if await _sleep_or_stop(stop, self._backoff_s()):
                    return
                continue
            try:
                if self._on_resync is not None:
                    await self._on_resync()
                await self._listen(key, stop)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._failures += 1
                logger.warning(
                    "user stream dropped failures=%s err=%s", self._failures, exc
                )
            finally:
                await self._close_key(key)
            if await _sleep_or_stop(stop, self._backoff_s()):
                return

    async def _listen(self, key: str, stop: asyncio.Event) -> None:
        url = f"{self._config.ws_stream_url.rstrip('/')}/ws/{key}"
        async with self._connect(url) as ws:
            while not stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=self._keepalive_s)
                except asyncio.TimeoutError:
                    await self._keepalive_key(key)
                    continue
                if isinstance(raw, bytes):
                    try:
                        raw = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        continue
                try:
                    message = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                symbols = extract_symbols(message)
                if symbols:
                    await self._on_symbols(symbols)
                if self._on_event is not None:
                    events = extract_order_events(message)
                    if events:
                        await self._on_event(events)

    async def _create_key(self) -> str:
        key = await asyncio.to_thread(
            _http_listen_key,
            "POST",
            self._config.rest_base_url,
            self._config.api_key,
            self._config.request_timeout_ms / 1000,
        )
        if not key:
            raise RuntimeError("listenKey creation returned no key")
        return key

    async def _keepalive_key(self, key: str) -> None:
        _ = key
        await asyncio.to_thread(
            _http_listen_key,
            "PUT",
            self._config.rest_base_url,
            self._config.api_key,
            self._config.request_timeout_ms / 1000,
        )

    async def _close_key(self, key: str) -> None:
        try:
            await asyncio.to_thread(
                _http_listen_key,
                "DELETE",
                self._config.rest_base_url,
                self._config.api_key,
                self._config.request_timeout_ms / 1000,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("user stream close key failed: %s", exc)

    def _backoff_s(self) -> float:
        base_ms: int = self._config.reconnect_delay_ms
        if base_ms < 1:
            base_ms = 1
        grown: float = (base_ms / 1000) * float(2 ** min(self._failures, 6))
        if grown > MAX_BACKOFF_S:
            return MAX_BACKOFF_S
        return grown


async def _sleep_or_stop(stop: asyncio.Event, delay_s: float) -> bool:
    """True when ``stop`` fired first (caller should return)."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=max(delay_s, 0))
        return True
    except asyncio.TimeoutError:
        return False
