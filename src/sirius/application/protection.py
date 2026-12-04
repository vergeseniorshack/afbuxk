# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""WS protection watcher: every fill gets a STOP, with or without the LLM.

Subscribes to the futures user-data stream. Any fill-affected symbol is
re-checked: an open position without a whole-position STOP gets one at
entry reversed by 2x ATR(1h) (existing STOPs are kept, never replaced).
Full sweeps on start and every reconnect cover gaps the stream missed.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from time import monotonic
from typing import Any
from uuid import uuid4

from sirius.core.config import BinanceConfig
from sirius.infra.binance.user_stream import OrderEvent, UserDataStream
from sirius.notify.base import Level
from sirius.notify.cards import (
    build_cancel_card,
    build_close_card,
    build_fill_card,
    build_order_card,
    event_fallback_text,
)
from sirius.tools import ToolContext
from sirius.tools.trade import ensure_protective_stop

logger = logging.getLogger(__name__)

COOLDOWN_S = 120.0
ORDER_DEDUP_S = 3600.0
CLOSE_COOLDOWN_S = 300.0
FILL_CLOSE_SUPPRESS_S = 120.0


class ProtectionWatcher:
    """Own the user-data stream and fill every protection gap it finds."""

    def __init__(
        self,
        *,
        config: BinanceConfig,
        deps: Any,
        notifier: Any,
        stream: Any | None = None,
        cooldown_s: float = COOLDOWN_S,
        push_card: Any | None = None,
    ) -> None:
        self._deps = deps
        self._notifier = notifier
        self._cooldown_s = cooldown_s
        self._push_card = push_card
        self._cool: dict[str, float] = {}
        self._seen_orders: dict[str, float] = {}
        self._recent_fills: dict[str, float] = {}
        self._close_cool: dict[str, float] = {}
        self._stream = stream or UserDataStream(
            config,
            self.handle_symbols,
            self.sweep_all,
            on_event=self.handle_order_events,
        )

    async def run(self, stop: asyncio.Event) -> None:
        """Sweep once, then stream forever (or until ``stop``). Never raises."""
        try:
            await self.sweep_all()
            await self._stream.run(stop)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("protection watcher stopped: %s", exc)

    async def sweep_all(self) -> None:
        """Re-check every open position (start, reconnect, missed fills)."""
        try:
            rows = await self._deps.client.get_position(None)
        except Exception as exc:
            logger.warning("protection sweep skipped: position unreadable: %s", exc)
            return
        symbols: set[str] = set()
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, Mapping):
                continue
            try:
                amount = abs(float(row.get("positionAmt", 0)))
            except (TypeError, ValueError):
                continue
            if amount == 0:
                continue
            symbol = str(row.get("symbol", "")).strip().upper()
            if symbol:
                symbols.add(symbol)
        if symbols:
            await self.handle_symbols(symbols)

    async def handle_symbols(self, symbols: set[str]) -> None:
        """Ensure STOP cover for each symbol (deduped, never raises)."""
        for symbol in sorted(symbols):
            now = monotonic()
            if now - self._cool.get(symbol, 0.0) < self._cooldown_s:
                continue
            self._cool[symbol] = now
            ctx = ToolContext(
                trace_id=uuid4().hex, session_id="protection", deps=self._deps
            )
            try:
                note = await ensure_protective_stop(self._deps, ctx, symbol, None)
            except Exception as exc:
                logger.warning("protection %s error: %s", symbol, exc)
                await self._notify(
                    Level.WARN,
                    f"⚠️ 保护检查异常 {symbol}",
                    str(exc),
                    f"protection-error-{symbol}",
                )
                continue
            if note is None or note.get("status") == "kept":
                logger.info("protection %s already covered", symbol)
                continue
            if note.get("status") == "placed":
                trigger = note.get("triggerPrice", "?")
                logger.info("protection %s STOP placed @ %s", symbol, trigger)
                await self._notify(
                    Level.INFO,
                    f"🛡️ 已自动补 STOP {symbol} @ {trigger}",
                    f"WS 检测到成交后缺保护，已自动补 STOP @ {trigger}。",
                    f"protection-{symbol}",
                )
                continue
            detail = str(note.get("detail", note.get("status", "unknown")))
            logger.warning("protection %s uncovered: %s", symbol, detail)
            await self._notify(
                Level.WARN,
                f"⚠️ 持仓缺保护 {symbol}",
                detail,
                f"protection-warn-{symbol}",
            )

    async def handle_order_events(self, events: list[OrderEvent]) -> None:
        """Push WS execution confirmations (deduped, never raises).

        - order/fill/cancel: one push per orderId (dedup window 1h).
        - close (ACCOUNT_UPDATE归零): per-symbol cooldown; skipped when a
          fill for the same symbol arrived just before (the fill card
          already covers it) to avoid double pushes for one close.
        """
        for event in events:
            try:
                await self._handle_order_event(event)
            except Exception as exc:
                logger.debug("order event notify failed: %s", exc)

    async def _handle_order_event(self, event: OrderEvent) -> None:
        now = monotonic()
        if event.kind in ("order", "fill", "cancel"):
            key = f"{event.kind}:{event.symbol}:{event.order_id or event.status}"
            if now - self._seen_orders.get(key, 0.0) < ORDER_DEDUP_S:
                return
            self._seen_orders[key] = now
            if len(self._seen_orders) > 1000:
                self._seen_orders = {
                    k: v
                    for k, v in sorted(self._seen_orders.items(), key=lambda kv: kv[1])[
                        -500:
                    ]
                }
            if event.kind == "fill":
                self._recent_fills[event.symbol] = now
                card = build_fill_card(event)
                title, body = event_fallback_text(event)
                await self._push(Level.INFO, card, title, body, key)
            elif event.kind == "order":
                card = build_order_card(event)
                title, body = event_fallback_text(event)
                await self._push(Level.INFO, card, title, body, key)
            else:
                card = build_cancel_card(event)
                title, body = event_fallback_text(event)
                await self._push(Level.WARN, card, title, body, key)
            return
        if event.kind == "close":
            filled_at = self._recent_fills.get(event.symbol, 0.0)
            if now - filled_at < FILL_CLOSE_SUPPRESS_S:
                logger.info("close %s suppressed (fill card just sent)", event.symbol)
                return
            if now - self._close_cool.get(event.symbol, 0.0) < CLOSE_COOLDOWN_S:
                return
            self._close_cool[event.symbol] = now
            card = build_close_card(event)
            title, body = event_fallback_text(event)
            await self._push(Level.INFO, card, title, body, f"close-{event.symbol}")

    async def _push(
        self,
        level: Any,
        card: dict[str, Any],
        title: str,
        body: str,
        dedup_key: str,
    ) -> None:
        if self._push_card is not None:
            try:
                await self._push_card(card, level, title, body, dedup_key)
                return
            except Exception as exc:
                logger.debug("protection card push failed: %s", exc)
        await self._notify(level, title, body, dedup_key)

    async def _notify(self, level: Any, title: str, body: str, dedup_key: str) -> None:
        try:
            await self._notifier.send(level, title, body, dedup_key=dedup_key)
        except Exception as exc:
            logger.debug("protection notify failed: %s", exc)
