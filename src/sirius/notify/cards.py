# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""WS execution card builders (挂单/成交/撤单/平仓).

Visual language mirrors ``overview.py`` (wide-screen interactive card,
colored header, ``lark_md`` fields) so the message stream looks like one
family. Routine pushes are WS execution confirmations + 账户总览 only;
scan / manage ticks stay log-only.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any

from sirius.infra.binance.user_stream import OrderEvent


def now_label() -> str:
    return _dt.datetime.now().strftime("%m-%d %H:%M")


def _base_card(
    title: str, template: str, elements: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": template,
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": elements,
    }


def _md(text: str) -> dict[str, Any]:
    return {"tag": "markdown", "content": text}


def _fields(items: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "tag": "div",
        "fields": [
            {"text": {"tag": "lark_md", "content": f"**{k}**\n{v}"}, "is_short": True}
            for k, v in items
        ],
    }


def describe_fill_direction(event: OrderEvent) -> str:
    """Human direction: 开多/开空/平多/平空 (falls back to raw side)."""
    side = event.side.upper()
    ps = event.position_side.upper()
    if ps == "LONG":
        if side == "BUY":
            return "开多"
        if side == "SELL":
            return "平多"
    elif ps == "SHORT":
        if side == "SELL":
            return "开空"
        if side == "BUY":
            return "平空"
    if side == "BUY":
        return "买入"
    if side == "SELL":
        return "卖出"
    return event.side or "成交"


def _event_fields(event: OrderEvent) -> list[tuple[str, str]]:
    fields: list[tuple[str, str]] = []
    if event.kind in ("fill", "order"):
        fields.append(("方向", describe_fill_direction(event)))
        if event.price:
            fields.append(("成交价" if event.kind == "fill" else "委托价", event.price))
        if event.qty:
            fields.append(("数量", event.qty))
    elif event.kind == "cancel":
        if event.order_type:
            fields.append(("类型", event.order_type))
        if event.price:
            fields.append(("委托价", event.price))
        if event.qty:
            fields.append(("数量", event.qty))
    elif event.kind == "close" and event.entry_price:
        fields.append(("开仓价", event.entry_price))
    if event.order_id:
        fields.append(("订单号", f"`{event.order_id}`"))
    return fields


def build_fill_card(event: OrderEvent, *, when: str | None = None) -> dict[str, Any]:
    label = when or now_label()
    direction = describe_fill_direction(event)
    title = f"✅ 完全成交 {event.symbol} · {direction} {label}"
    elements: list[dict[str, Any]] = []
    fields = _event_fields(event)
    if fields:
        elements.append(_fields(fields))
    elements.append(_md("⚡ WS 执行确认 · 盈亏见账户总览"))
    return _base_card(title, "green", elements)


def build_cancel_card(event: OrderEvent, *, when: str | None = None) -> dict[str, Any]:
    label = when or now_label()
    title = f"⚠️ 挂单已撤 {event.symbol} {label}"
    elements: list[dict[str, Any]] = []
    fields = _event_fields(event)
    if fields:
        elements.append(_fields(fields))
    reason = "到期" if event.status == "EXPIRED" else "已撤销"
    elements.append(_md(f"⚡ WS 执行确认 · {reason}"))
    return _base_card(title, "orange", elements)


def build_close_card(event: OrderEvent, *, when: str | None = None) -> dict[str, Any]:
    label = when or now_label()
    title = f"📕 持仓已平 {event.symbol} {label}"
    elements: list[dict[str, Any]] = []
    fields = _event_fields(event)
    if fields:
        elements.append(_fields(fields))
    elements.append(_md("⚡ WS 执行确认 · 数量归零，盈亏见账户总览"))
    return _base_card(title, "blue", elements)


def build_order_card(event: OrderEvent, *, when: str | None = None) -> dict[str, Any]:
    label = when or now_label()
    direction = describe_fill_direction(event)
    title = f"📝 挂单已挂出 {event.symbol} · {direction} {label}"
    elements: list[dict[str, Any]] = []
    fields = _event_fields(event)
    if fields:
        elements.append(_fields(fields))
    elements.append(_md("⚡ WS 执行确认 · 成交后另有推送"))
    return _base_card(title, "blue", elements)


def event_fallback_text(event: OrderEvent) -> tuple[str, str]:
    """Chinese title + body for transports without card support."""
    label = now_label()
    if event.kind == "order":
        title = (
            f"📝 挂单已挂出 {event.symbol} · {describe_fill_direction(event)} {label}"
        )
        bits = [b for b in (event.price, event.qty) if b]
        body = " ".join(bits)
        if event.order_id:
            body = f"{body} #{event.order_id}".strip()
        return title, body
    if event.kind == "fill":
        title = f"✅ 完全成交 {event.symbol} · {describe_fill_direction(event)} {label}"
        bits = [b for b in (event.price, event.qty) if b]
        body = " ".join(bits)
        if event.order_id:
            body = f"{body} #{event.order_id}".strip()
        return title, body
    if event.kind == "cancel":
        reason = "到期" if event.status == "EXPIRED" else "已撤销"
        title = f"⚠️ 挂单已撤 {event.symbol} {label}"
        body = reason
        if event.order_id:
            body = f"{body} #{event.order_id}".strip()
        return title, body
    title = f"📕 持仓已平 {event.symbol} {label}"
    return title, "数量归零，盈亏见账户总览"
