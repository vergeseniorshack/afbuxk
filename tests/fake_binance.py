# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Programmable in-memory Binance stand-in for integration tests.

Covers the REST subset B4/B5 need (no network): balances, positions,
open orders, klines, mark price, order placement with ``clientOrderId``
dedup (replay returns the first result), cancellation, and a synthetic
mark-price tick replay helper.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class PlacedOrder:
    symbol: str
    side: str
    type: str
    quantity: str | None
    price: str | None = None
    client_order_id: str | None = None
    order_id: int = 0


class FakeBinance:
    """Minimal scriptable exchange (single instance per test)."""

    def __init__(self) -> None:
        self.balances: dict[str, str] = {"USDT": "1000"}
        self.positions: list[dict[str, object]] = []
        self.open_orders: list[dict[str, object]] = []
        self.klines_data: dict[tuple[str, str], list[list[object]]] = {}
        self.mark_prices: dict[str, str] = {}
        self.rejections: list[str] = []
        self.tradable_symbols = ["BTCUSDT", "ETHUSDT"]
        self.tradfi_symbols: list[str] = []
        self.position_mode = {"dualSidePosition": False}
        self.symbol_configs: dict[str, dict[str, object]] = {}
        self.algos: list[dict[str, object]] = []
        self.last_order_kwargs: dict[str, object] = {}
        self.last_algo_kwargs: dict[str, object] = {}
        self._orders: dict[str, PlacedOrder] = {}
        self._by_id: dict[int, PlacedOrder] = {}
        self._next_id = 1
        self._next_algo_id = 100

    # -- market data --
    def set_klines(self, symbol: str, interval: str, rows: list[list[object]]) -> None:
        self.klines_data[(symbol, interval)] = rows

    async def klines(
        self,
        symbol: str,
        interval: str,
        limit: int = 500,
        *,
        start_time: int | None = None,
        end_time: int | None = None,
    ) -> list[list[object]]:
        rows = list(self.klines_data.get((symbol, interval), []))
        if start_time is not None or end_time is not None:
            kept = []
            for row in rows:
                ts = row[0] if row else None
                if not isinstance(ts, (int, float)) or isinstance(ts, bool):
                    continue
                if start_time is not None and ts < start_time:
                    continue
                if end_time is not None and ts > end_time:
                    continue
                kept.append(row)
            rows = kept
        return rows[-limit:]

    async def mark_price(self, symbol: str) -> dict[str, object]:
        return {"symbol": symbol, "markPrice": self.mark_prices.get(symbol, "50000")}

    async def server_time(self) -> int:
        return 1719900000000

    # -- account --
    async def get_balance(self, asset: str = "USDT") -> list[dict[str, object]]:
        return [
            {
                "asset": asset,
                "balance": self.balances.get(asset, "0"),
                "availableBalance": self.balances.get(asset, "0"),
                "crossUnPnl": "0",
            }
        ]

    async def get_account_summary(self) -> dict[str, object]:
        usdt = self.balances.get("USDT", "0")
        return {
            "totalWalletBalance": usdt,
            "availableBalance": usdt,
            "totalMarginBalance": usdt,
        }

    async def get_position(self, symbol: str | None = None) -> list[dict[str, object]]:
        rows = self.positions
        if symbol:
            rows = [r for r in rows if r.get("symbol") == symbol]
        return [dict(r) for r in rows]

    async def get_open_orders(
        self, symbol: str | None = None
    ) -> list[dict[str, object]]:
        rows = self.open_orders
        if symbol:
            rows = [r for r in rows if r.get("symbol") == symbol]
        return [dict(r) for r in rows]

    # -- trading --
    async def place_order(
        self,
        symbol: str,
        side: str,
        type: str,
        quantity: str | None = None,
        price: str | None = None,
        position_side: str | None = None,
        time_in_force: str | None = None,
        reduce_only: bool | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, object]:
        self.last_order_kwargs = {
            "position_side": position_side,
            "time_in_force": time_in_force,
            "reduce_only": reduce_only,
            "client_order_id": client_order_id,
        }
        if self.rejections:
            raise ValueError(self.rejections.pop(0))
        if client_order_id and client_order_id in self._orders:
            replayed = self._orders[client_order_id]
            return {"orderId": replayed.order_id, "replayed": True}
        order = PlacedOrder(
            symbol=symbol,
            side=side,
            type=type,
            quantity=quantity,
            price=price,
            client_order_id=client_order_id,
            order_id=self._next_id,
        )
        self._next_id += 1
        if client_order_id:
            self._orders[client_order_id] = order
        self._by_id[order.order_id] = order
        return {"orderId": order.order_id}

    async def cancel_order(
        self,
        symbol: str,
        order_id: int | None = None,
        orig_client_order_id: str | None = None,
    ) -> dict[str, object]:
        _ = orig_client_order_id
        if order_id is None or order_id not in self._by_id:
            raise ValueError("order not found")
        order_id = int(order_id)
        self._by_id.pop(order_id, None)
        return {"orderId": order_id, "status": "CANCELED"}

    # -- extended client surface (B4 tools) --
    async def get_tradable_symbols(self) -> list[str]:
        return list(self.tradable_symbols)

    async def get_tradfi_symbols(self) -> list[str]:
        return list(self.tradfi_symbols)

    async def get_ticker_24hr(
        self, symbol: str | None = None
    ) -> list[dict[str, object]] | dict[str, object]:
        row = {"symbol": symbol or "BTCUSDT", "priceChangePercent": "1.5"}
        return row if symbol else [row]

    async def get_global_long_short(
        self, symbol: str, period: str, limit: int = 30
    ) -> dict[str, object]:
        return {"symbol": symbol, "period": period, "limit": limit, "ratios": []}

    async def get_top_trader_accounts(
        self, symbol: str, period: str, limit: int = 30
    ) -> dict[str, object]:
        return {"symbol": symbol, "period": period, "limit": limit, "ratios": []}

    async def get_top_trader_positions(
        self, symbol: str, period: str, limit: int = 30
    ) -> dict[str, object]:
        return {"symbol": symbol, "period": period, "limit": limit, "ratios": []}

    async def get_taker_buy_sell(
        self, symbol: str, period: str, limit: int = 30
    ) -> dict[str, object]:
        return {"symbol": symbol, "period": period, "limit": limit, "ratios": []}

    async def get_mark_price(self, symbol: str) -> dict[str, object]:
        return {
            "symbol": symbol,
            "markPrice": self.mark_prices.get(symbol, "0"),
            "lastFundingRate": "0.0001",
        }
    async def get_open_interest(self, symbol: str) -> dict[str, object]:
        return {"symbol": symbol, "openInterest": "100"}

    async def income(
        self,
        start_time: int,
        end_time: int,
        *,
        symbol: str | None = None,
        page: int = 1,
        limit: int = 1000,
    ) -> list[dict[str, object]]:
        _ = (start_time, end_time, symbol, page, limit)
        return []

    async def get_position_mode(self) -> dict[str, object]:
        return dict(self.position_mode)

    async def get_symbol_config(
        self, symbol: str | None = None
    ) -> list[dict[str, object]]:
        if symbol and symbol in self.symbol_configs:
            return [dict(self.symbol_configs[symbol])]
        return [
            {"symbol": symbol or "BTCUSDT", "leverage": 5, "marginType": "ISOLATED"}
        ]

    async def get_commission_rate(self, symbol: str) -> dict[str, object]:
        return {
            "symbol": symbol,
            "makerCommissionRate": "0.000200",
            "takerCommissionRate": "0.000500",
        }

    async def get_leverage_bracket(
        self, symbol: str | None = None
    ) -> list[dict[str, object]]:
        return [{"symbol": symbol or "BTCUSDT", "brackets": []}]

    async def query_order(
        self,
        symbol: str,
        order_id: int | None = None,
        orig_client_order_id: str | None = None,
    ) -> dict[str, object]:
        if order_id is not None and order_id in self._by_id:
            order = self._by_id[order_id]
            return {"orderId": order_id, "symbol": order.symbol, "status": "NEW"}
        raise ValueError("order not found")

    async def cancel_all_orders(self, symbol: str) -> dict[str, object]:
        ids = [oid for oid, o in self._by_id.items() if o.symbol == symbol]
        for oid in ids:
            del self._by_id[oid]
        return {"symbol": symbol, "cancelled": ids}

    async def modify_order(
        self,
        symbol: str,
        order_id: int,
        side: str,
        quantity: str | None = None,
        price: str | None = None,
    ) -> dict[str, object]:
        if order_id not in self._by_id:
            raise ValueError("order not found")
        return {"orderId": order_id, "quantity": quantity, "price": price}

    async def set_leverage(self, symbol: str, leverage: int) -> dict[str, object]:
        if not 1 <= leverage <= 10:
            raise ValueError("leverage must be 1-10")
        return {"symbol": symbol, "leverage": leverage}

    async def set_margin_type(self, symbol: str, margin_type: str) -> dict[str, object]:
        return {"symbol": symbol, "marginType": margin_type}

    async def new_algo_order(
        self,
        symbol: str,
        side: str,
        type: str,
        trigger_price: str,
        close_position: bool | None = None,
        quantity: str | None = None,
        position_side: str | None = None,
        working_type: str = "MARK_PRICE",
        client_algo_id: str | None = None,
        reduce_only: bool | None = None,
    ) -> dict[str, object]:
        _ = working_type
        self.last_algo_kwargs = {
            "close_position": close_position,
            "quantity": quantity,
            "client_algo_id": client_algo_id,
            "reduce_only": reduce_only,
        }
        if close_position and any(
            a["symbol"] == symbol
            and a["side"] == side
            and a.get("close_position")
            and a.get("orderType") == type
            for a in self.algos
        ):
            raise ValueError("-4130 existing closePosition order")
        algo_id = self._next_algo_id
        self._next_algo_id += 1
        self.algos.append(
            {
                "algoId": algo_id,
                "symbol": symbol,
                "side": side,
                "orderType": type,
                "close_position": close_position,
                "closePosition": close_position,
                "trigger_price": trigger_price,
                "triggerPrice": trigger_price,
                "quantity": quantity or "0.0",
            }
        )
        return {"algoId": algo_id}

    async def current_algo_open_orders(
        self, symbol: str | None = None
    ) -> list[dict[str, object]]:
        rows = self.algos
        if symbol:
            rows = [a for a in rows if a["symbol"] == symbol]
        return [dict(a) for a in rows]

    async def cancel_algo_order(self, algo_id: int) -> dict[str, object]:
        kept = [a for a in self.algos if a["algoId"] != algo_id]
        if len(kept) == len(self.algos):
            raise ValueError("algo not found")
        self.algos = kept
        return {"algoId": algo_id, "status": "CANCELED"}

    # -- synthetic replay --
    def replay_ticks(self, symbol: str, prices: list[str]) -> list[dict[str, str]]:
        """Build mark-price tick dicts for synthetic replay tests."""
        return [{"symbol": symbol, "markPrice": p} for p in prices]

    async def close(self) -> None:
        return None

    @property
    def placed_count(self) -> int:
        return len(self._by_id)
