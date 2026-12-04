# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Tests for WS execution cards: Chinese + overview card style."""

from __future__ import annotations

from sirius.brain.prompts import build_system_prompt
from sirius.infra.binance.user_stream import OrderEvent
from sirius.notify.cards import (
    build_cancel_card,
    build_close_card,
    build_fill_card,
    build_order_card,
    describe_fill_direction,
    event_fallback_text,
)


def test_system_prompt_prefers_maker_and_chinese_summary() -> None:
    text = build_system_prompt("scan")
    assert "maker" in text.lower()
    assert "Chinese" in text or "中文" in text
    assert "one-line summary" in text


def test_direction_mapping() -> None:
    cases = [
        ("BUY", "LONG", "开多"),
        ("SELL", "LONG", "平多"),
        ("SELL", "SHORT", "开空"),
        ("BUY", "SHORT", "平空"),
        ("BUY", "BOTH", "买入"),
        ("SELL", "BOTH", "卖出"),
    ]
    for side, ps, expected in cases:
        assert (
            describe_fill_direction(
                OrderEvent(kind="fill", symbol="X", side=side, position_side=ps)
            )
            == expected
        )


def test_order_fill_cancel_close_cards_share_overview_style() -> None:
    order = OrderEvent(
        kind="order",
        symbol="BTCUSDT",
        side="BUY",
        position_side="LONG",
        order_type="LIMIT",
        price="67000",
        qty="0.01",
        order_id="11",
    )
    order_card = build_order_card(order)
    assert order_card["config"] == {"wide_screen_mode": True}
    assert order_card["header"]["template"] == "blue"
    assert "挂单已挂出 BTCUSDT" in order_card["header"]["title"]["content"]
    assert "开多" in order_card["header"]["title"]["content"]
    order_title, _ = event_fallback_text(order)
    assert "挂单已挂出 BTCUSDT" in order_title

    fill = OrderEvent(
        kind="fill",
        symbol="BTCUSDT",
        side="BUY",
        position_side="LONG",
        price="67000.5",
        qty="0.01",
        order_id="123",
    )
    card = build_fill_card(fill)
    assert card["header"]["template"] == "green"
    assert "完全成交 BTCUSDT" in card["header"]["title"]["content"]
    assert "开多" in card["header"]["title"]["content"]
    title, _ = event_fallback_text(fill)
    assert "完全成交 BTCUSDT" in title

    cancel = OrderEvent(
        kind="cancel",
        symbol="ETHUSDT",
        status="EXPIRED",
        order_id="7",
    )
    cancel_card = build_cancel_card(cancel)
    assert cancel_card["header"]["template"] == "orange"
    assert "挂单已撤 ETHUSDT" in cancel_card["header"]["title"]["content"]
    cancel_title, cancel_body = event_fallback_text(cancel)
    assert "挂单已撤 ETHUSDT" in cancel_title and "到期" in cancel_body

    close = OrderEvent(kind="close", symbol="SOLUSDT")
    close_card = build_close_card(close)
    assert close_card["header"]["template"] == "blue"
    assert "持仓已平 SOLUSDT" in close_card["header"]["title"]["content"]
