# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""Async facade over the official Binance USDⓈ-M Futures REST SDK."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Mapping
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from enum import Enum
from time import monotonic
from typing import Any

from binance_sdk_derivatives_trading_usds_futures import (
    derivatives_trading_usds_futures as futures_sdk,
)
from binance_sdk_derivatives_trading_usds_futures.rest_api.models.enums import (
    KlineCandlestickDataIntervalEnum,
    LongShortRatioPeriodEnum,
    TakerBuySellVolumePeriodEnum,
    TopTraderLongShortRatioAccountsPeriodEnum,
    TopTraderLongShortRatioPositionsPeriodEnum,
)

from sirius.core.config import BinanceConfig

from .rate_limiter import RateLimiter

# Protocol sanity bound for leverage values (not a risk policy; per-trade
# risk caps arrive in phase 2 and live in the tool layer).
MAX_ALLOWED_LEVERAGE = 10

_LONG_SHORT_PERIODS = {
    "5m": LongShortRatioPeriodEnum.PERIOD_5m,
    "15m": LongShortRatioPeriodEnum.PERIOD_15m,
    "30m": LongShortRatioPeriodEnum.PERIOD_30m,
    "1h": LongShortRatioPeriodEnum.PERIOD_1h,
    "2h": LongShortRatioPeriodEnum.PERIOD_2h,
    "4h": LongShortRatioPeriodEnum.PERIOD_4h,
    "6h": LongShortRatioPeriodEnum.PERIOD_6h,
    "12h": LongShortRatioPeriodEnum.PERIOD_12h,
    "1d": LongShortRatioPeriodEnum.PERIOD_1d,
}


class BinanceCredentialsError(RuntimeError):
    """Raised when a signed Binance endpoint has no complete credentials."""


class BinanceFuturesRestClient:
    """Read-only-friendly async client for public USDⓈ-M Futures endpoints."""

    def __init__(
        self,
        config: BinanceConfig,
        *,
        sdk_client: Any | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.config = config
        self._limiter = limiter if limiter is not None else RateLimiter()
        self._sdk_client = (
            sdk_client if sdk_client is not None else self._build_sdk_client(config)
        )
        self._usdm_symbols: frozenset[str] | None = None
        self._signed_request_lock = asyncio.Lock()
        self._last_signed_request = 0.0

    @staticmethod
    def _build_sdk_client(config: BinanceConfig) -> Any:
        factory = getattr(futures_sdk, "ConfigurationRestAPI")
        configuration = factory(
            api_key=config.api_key,
            api_secret=config.api_secret,
            base_path=config.rest_base_url,
            timeout=config.request_timeout_ms,
        )
        return futures_sdk.DerivativesTradingUsdsFutures(config_rest_api=configuration)

    @staticmethod
    def _response_used_weight(response: Any) -> int | None:
        """Best-effort ``X-MBX-USED-WEIGHT`` extraction for calibration."""
        for attr in ("headers", "header", "response_headers"):
            headers = getattr(response, attr, None)
            if isinstance(headers, Mapping):
                for key in (
                    "x-mbx-used-weight-1m",
                    "x-mbx-used-weight",
                    "X-MBX-USED-WEIGHT-1M",
                    "X-MBX-USED-WEIGHT",
                ):
                    if key in headers:
                        try:
                            return int(str(headers[key]).strip())
                        except (TypeError, ValueError):
                            return None
        return None

    @staticmethod
    def _kline_weight(limit: int | None) -> int:
        if limit is None or limit < 100:
            return 1
        if limit < 500:
            return 2
        if limit <= 1000:
            return 5
        return 10

    @staticmethod
    def _validate_client_id(value: str | None, field: str) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError(f"{field} must not be empty")
        if len(text) > 36 or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
            raise ValueError(f"{field} must match [A-Za-z0-9_-] and be ≤36 chars")
        return text

    async def _call(
        self,
        method: Callable[..., Any],
        *args: Any,
        weight: int = 1,
        **kwargs: Any,
    ) -> Any:
        """Run the SDK's blocking requests off the event loop."""

        await self._limiter.acquire(weight)

        def invoke() -> Any:
            response = method(*args, **kwargs)
            data_method = getattr(response, "data", None)
            return data_method() if callable(data_method) else response

        raw = await asyncio.to_thread(method, *args, **kwargs)
        self._limiter.calibrate(self._response_used_weight(raw))
        data_method = getattr(raw, "data", None)
        data = data_method() if callable(data_method) else raw
        # Every public method returns plain JSON shapes (dict/list/scalars);
        # SDK model objects never leak past this boundary.
        return self._jsonable(data)

    @classmethod
    def _raw_dict(cls, value: Any) -> dict[str, Any]:
        result = cls._jsonable(value)
        if not isinstance(result, Mapping):
            raise TypeError(f"Unsupported Binance response row: {type(value)!r}")
        return dict(result)

    @classmethod
    def _jsonable(cls, value: Any) -> Any:
        """Unwrap generated SDK models into the shape returned by Binance."""

        if isinstance(value, Enum):
            return value.value
        if isinstance(value, Mapping):
            return {
                str(key): cls._jsonable(item)
                for key, item in value.items()
                # SDK envelope noise, never exchange data.
                if not (key == "additional_properties" and item == {})
            }
        if isinstance(value, (list, tuple)):
            return [cls._jsonable(item) for item in value]

        actual_instance = getattr(value, "actual_instance", None)
        if actual_instance is not None:
            return cls._jsonable(actual_instance)

        to_dict = getattr(value, "to_dict", None)
        if callable(to_dict):
            return cls._jsonable(to_dict())
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            return cls._jsonable(model_dump(by_alias=True, exclude_none=False))
        return value

    @classmethod
    def normalize_response(cls, value: Any) -> Any:
        """Return a JSON-compatible response for tools and callers."""

        return cls._jsonable(value)

    @classmethod
    def _raw_rows(cls, value: Any) -> list[dict[str, Any]]:
        actual = getattr(value, "actual_instance", value)
        if isinstance(actual, Mapping):
            for key in ("orders", "data", "rows"):
                nested = actual.get(key)
                if isinstance(nested, list):
                    return [cls._raw_dict(row) for row in nested]
            return [cls._raw_dict(actual)]
        if isinstance(actual, (list, tuple)):
            return [cls._raw_dict(row) for row in actual]
        return [cls._raw_dict(actual)]

    async def _call_rows(
        self,
        method: Callable[..., Any],
        *args: Any,
        weight: int = 1,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        """Run a blocking SDK call and preserve its rows as raw dictionaries."""

        await self._limiter.acquire(weight)

        def invoke() -> tuple[list[dict[str, Any]], int | None]:
            response = method(*args, **kwargs)
            data_method = getattr(response, "data", None)
            data = data_method() if callable(data_method) else response
            rows = self._raw_rows(data)
            return rows, self._response_used_weight(response)

        rows, used_weight = await asyncio.to_thread(invoke)
        self._limiter.calibrate(used_weight)
        return rows

    async def _signed_call_rows(
        self,
        method: Callable[..., Any],
        *args: Any,
        weight: int = 1,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        """Serialize signed calls and stay below Binance's IP weight budget."""

        async with self._signed_request_lock:
            await self._wait_for_signed_request()
            try:
                return await self._call_rows(method, *args, weight=weight, **kwargs)
            finally:
                self._last_signed_request = monotonic()

    async def _signed_call(
        self,
        method: Callable[..., Any],
        *args: Any,
        weight: int = 1,
        **kwargs: Any,
    ) -> Any:
        """Serialize all signed calls, including trade endpoints."""

        async with self._signed_request_lock:
            await self._wait_for_signed_request()
            try:
                return await self._call(method, *args, weight=weight, **kwargs)
            finally:
                self._last_signed_request = monotonic()

    async def _wait_for_signed_request(self) -> None:
        elapsed_ms = (monotonic() - self._last_signed_request) * 1000
        wait_ms = self.config.signed_request_delay_ms - elapsed_ms
        if wait_ms > 0:
            await asyncio.sleep(wait_ms / 1000)

    def _require_signed_credentials(self) -> None:
        if not self.config.api_key or not self.config.api_secret:
            raise BinanceCredentialsError(
                "Signed Binance history endpoints require BINANCE_API_KEY "
                "and BINANCE_API_SECRET"
            )

    async def test_connectivity(self) -> None:
        """Check that the Futures REST endpoint is reachable."""

        await self._call(self._sdk_client.rest_api.test_connectivity)

    async def server_time(self) -> int:
        """Binance server time in ms epoch (GET /fapi/v1/time)."""

        result = await self._call(self._sdk_client.rest_api.check_server_time)
        data = self._raw_dict(result)
        ms = data.get("serverTime")
        if isinstance(ms, bool) or not isinstance(ms, (int, float)):
            raise TypeError(f"Unsupported server time: {ms!r}")
        return int(ms)

    async def exchange_info(self) -> Any:
        """Return exchange metadata, including tradable symbols and filters."""

        result = await self._call(
            self._sdk_client.rest_api.exchange_information, weight=20
        )
        symbols = (
            result.get("symbols")
            if isinstance(result, Mapping)
            else getattr(result, "symbols", None)
        )
        if symbols is not None:
            names: set[str] = set()
            for symbol in symbols:
                name = self._symbol_name(symbol)
                if name is not None:
                    names.add(name)
            self._usdm_symbols = frozenset(names)
        return result

    @staticmethod
    def _symbol_name(symbol: Any) -> str | None:
        if isinstance(symbol, str):
            return symbol.strip().upper()
        if isinstance(symbol, Mapping):
            value = symbol.get("symbol")
        else:
            value = getattr(symbol, "symbol", None)
        return value.strip().upper() if isinstance(value, str) else None

    @classmethod
    def _usdm_symbol_format(cls, symbol: str) -> str:
        normalized = symbol.strip().upper()
        if not normalized or not normalized.replace("_", "").isalnum():
            raise ValueError(f"Invalid Binance symbol: {symbol!r}")
        return normalized

    async def _validated_usdm_symbol(self, symbol: str) -> str:
        normalized = self._usdm_symbol_format(symbol)
        if self._usdm_symbols is None:
            await self.exchange_info()
        if self._usdm_symbols is not None and normalized in self._usdm_symbols:
            return normalized
        # 严校验：给出 Did you mean 提示，让 LLM 自纠而非静默映射
        candidates: list[str] = []
        if normalized.endswith("USDT") and self._usdm_symbols is not None:
            base = normalized[:-4]
            for prefix in ("1000", "1000000", "10000"):
                for cand in (f"{prefix}{normalized}", f"{prefix}{base}USDT"):
                    if cand in self._usdm_symbols and cand not in candidates:
                        candidates.append(cand)
                if base.startswith(prefix):
                    cand = base[len(prefix) :] + "USDT"
                    if cand in self._usdm_symbols and cand not in candidates:
                        candidates.append(cand)
        if candidates:
            candidates.sort(key=len)
            hint = f" Did you mean {candidates[0]!r}? Use exact symbol from get_tradable_symbols."
            raise ValueError(f"Not a USD\u24c8-M Futures symbol: {symbol!r}.{hint}")
        raise ValueError(
            f"Not a USD\u24c8-M Futures symbol: {symbol!r}. Use exact symbol from get_tradable_symbols."
        )

    async def mark_price(self, symbol: str | None = None) -> Any:
        """Return the current mark price for one symbol or all symbols."""

        typed_symbol = (
            await self._validated_usdm_symbol(symbol) if symbol is not None else None
        )
        return await self._call(
            self._sdk_client.rest_api.mark_price, typed_symbol, weight=2
        )

    async def ticker(self, symbol: str | None = None) -> Any:
        """Return the latest symbol price ticker."""

        typed_symbol = (
            await self._validated_usdm_symbol(symbol) if symbol is not None else None
        )
        return await self._call(
            self._sdk_client.rest_api.symbol_price_ticker,
            typed_symbol,
        )

    async def klines(
        self,
        symbol: str,
        interval: str = "1m",
        *,
        start_time: int | None = None,
        end_time: int | None = None,
        limit: int | None = None,
    ) -> Any:
        """Return candlesticks using the SDK's typed interval enum."""

        try:
            typed_interval = KlineCandlestickDataIntervalEnum(interval)
        except ValueError as exc:
            raise ValueError(f"Unsupported kline interval: {interval}") from exc

        typed_symbol = await self._validated_usdm_symbol(symbol)
        return await self._call(
            self._sdk_client.rest_api.kline_candlestick_data,
            typed_symbol,
            typed_interval,
            start_time,
            end_time,
            limit,
            weight=self._kline_weight(limit),
        )

    async def all_orders(
        self,
        symbol: str = "",
        start_time: int | None = None,
        end_time: int | None = None,
        *,
        order_id: int | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Read account orders for a USDⓈ-M symbol and time window."""

        self._require_signed_credentials()
        typed_symbol = "" if not symbol else await self._validated_usdm_symbol(symbol)
        return await self._signed_call_rows(
            self._sdk_client.rest_api.all_orders,
            symbol=typed_symbol,
            order_id=order_id,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            recv_window=self.config.signed_recv_window_ms,
        )

    async def user_trades(
        self,
        symbol: str = "",
        start_time: int | None = None,
        end_time: int | None = None,
        *,
        from_id: int | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Read account fills for a USDⓈ-M symbol and time window."""

        self._require_signed_credentials()
        typed_symbol = "" if not symbol else await self._validated_usdm_symbol(symbol)
        return await self._signed_call_rows(
            self._sdk_client.rest_api.account_trade_list,
            symbol=typed_symbol,
            start_time=start_time,
            end_time=end_time,
            from_id=from_id,
            limit=limit,
            recv_window=self.config.signed_recv_window_ms,
        )

    async def income(
        self,
        start_time: int,
        end_time: int,
        *,
        symbol: str | None = None,
        page: int = 1,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Read account income records for a time window."""

        self._require_signed_credentials()
        return await self._signed_call_rows(
            self._sdk_client.rest_api.get_income_history,
            symbol=symbol,
            start_time=start_time,
            end_time=end_time,
            page=page,
            limit=limit,
            recv_window=self.config.signed_recv_window_ms,
        )

    async def all_algo_orders(
        self,
        symbol: str,
        start_time: int | None = None,
        end_time: int | None = None,
        *,
        algo_id: int | None = None,
        limit: int = 1000,
    ) -> list[dict[str, Any]]:
        """Read all conditional orders for a USDⓈ-M symbol and time window."""

        self._require_signed_credentials()
        typed_symbol = await self._validated_usdm_symbol(symbol)
        return await self._signed_call_rows(
            self._sdk_client.rest_api.query_all_algo_orders,
            symbol=typed_symbol,
            algo_id=algo_id,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            recv_window=self.config.signed_recv_window_ms,
        )

    async def leverage(self, symbol: str) -> int:
        """Return the current symbol leverage used for ROI display."""

        self._require_signed_credentials()
        typed_symbol = await self._validated_usdm_symbol(symbol)
        rows = await self._signed_call_rows(
            self._sdk_client.rest_api.symbol_configuration,
            symbol=typed_symbol,
            recv_window=self.config.signed_recv_window_ms,
        )
        if not rows or rows[0].get("leverage") in (None, ""):
            raise ValueError(f"Binance returned no leverage for {symbol!r}")
        return int(rows[0]["leverage"])

    # -- Tools helpers (Binance client related) --

    async def get_balance(self, asset: str | None = None) -> list[dict[str, Any]]:
        self._require_signed_credentials()
        rows = await self._signed_call_rows(
            self._sdk_client.rest_api.futures_account_balance_v3,
            recv_window=self.config.signed_recv_window_ms,
        )
        if asset:
            asset_u = asset.strip().upper()
            return [r for r in rows if str(r.get("asset", "")).upper() == asset_u]
        return rows

    async def get_account_summary(self) -> dict[str, Any]:
        """Account-wide totals (GET /fapi/v3/account), as returned."""

        self._require_signed_credentials()
        result = await self._signed_call(
            self._sdk_client.rest_api.account_information_v3,
            recv_window=self.config.signed_recv_window_ms,
        )
        if not isinstance(result, Mapping):
            raise TypeError(f"Unsupported account response: {type(result)!r}")
        return dict(result)

    async def get_position(self, symbol: str | None = None) -> list[dict[str, Any]]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol) if symbol else None
        rows = await self._signed_call_rows(
            self._sdk_client.rest_api.position_information_v3,
            symbol=typed,
            recv_window=self.config.signed_recv_window_ms,
        )
        # filter non-zero positionAmt like Java
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                amt = float(r.get("positionAmt", r.get("position_amt", 0)) or 0)
            except Exception:
                amt = 0
            if amt != 0:
                out.append(r)
        if out:
            return out
        # if no non-zero but symbol specified, return symbol-filtered raw
        if symbol:
            return [
                r
                for r in rows
                if str(r.get("symbol", "")).upper() == symbol.strip().upper()
            ]
        return out

    async def get_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol) if symbol else None
        return await self._signed_call_rows(
            self._sdk_client.rest_api.current_all_open_orders,
            symbol=typed,
            recv_window=self.config.signed_recv_window_ms,
        )

    async def get_position_mode(self) -> dict[str, Any]:
        self._require_signed_credentials()
        # returns dict with dualSidePosition
        result = await self._signed_call(
            self._sdk_client.rest_api.get_current_position_mode,
            recv_window=self.config.signed_recv_window_ms,
        )
        if isinstance(result, Mapping):
            return dict(result)
        return {"dualSidePosition": None}

    async def get_symbol_config(
        self, symbol: str | None = None
    ) -> list[dict[str, Any]]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol) if symbol else None
        return await self._signed_call_rows(
            self._sdk_client.rest_api.symbol_configuration,
            symbol=typed,
            recv_window=self.config.signed_recv_window_ms,
        )

    async def get_commission_rate(self, symbol: str) -> dict[str, Any]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol)
        result = await self._signed_call(
            self._sdk_client.rest_api.user_commission_rate,
            symbol=typed,
            recv_window=self.config.signed_recv_window_ms,
            weight=20,
        )
        if not isinstance(result, Mapping):
            raise TypeError(f"Unsupported commission response: {type(result)!r}")
        return dict(result)

    async def get_leverage_bracket(
        self, symbol: str | None = None
    ) -> list[dict[str, Any]]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol) if symbol else None
        # leverage bracket is signed but can also be weight 1 without auth in Java; we keep signed
        return await self._signed_call_rows(
            self._sdk_client.rest_api.notional_and_leverage_brackets,
            symbol=typed,
            recv_window=self.config.signed_recv_window_ms,
        )

    async def get_ticker_24hr(
        self, symbol: str | None = None
    ) -> list[dict[str, Any]] | dict[str, Any]:
        typed = await self._validated_usdm_symbol(symbol) if symbol else None
        # 24hr ticker: single symbol is cheap, full-market snapshot is heavy.
        result = await self._call(
            self._sdk_client.rest_api.ticker24hr_price_change_statistics,
            symbol=typed,
            weight=1 if typed else 40,
        )
        if isinstance(result, (list, dict)):
            return result
        raise TypeError(f"Unsupported ticker response: {type(result)!r}")

    async def get_global_long_short(
        self, symbol: str, period: str, limit: int = 30
    ) -> Any:
        typed = await self._validated_usdm_symbol(symbol)
        raw = await self._call(
            self._sdk_client.rest_api.long_short_ratio,
            symbol=typed,
            period=_LONG_SHORT_PERIODS[period],
            limit=limit,
        )
        return [] if raw is None else raw

    async def get_top_trader_accounts(
        self, symbol: str, period: str, limit: int = 30
    ) -> Any:
        typed = await self._validated_usdm_symbol(symbol)
        raw = await self._call(
            self._sdk_client.rest_api.top_trader_long_short_ratio_accounts,
            symbol=typed,
            period=TopTraderLongShortRatioAccountsPeriodEnum(period),
            limit=limit,
        )
        return [] if raw is None else raw

    async def get_top_trader_positions(
        self, symbol: str, period: str, limit: int = 30
    ) -> Any:
        typed = await self._validated_usdm_symbol(symbol)
        raw = await self._call(
            self._sdk_client.rest_api.top_trader_long_short_ratio_positions,
            symbol=typed,
            period=TopTraderLongShortRatioPositionsPeriodEnum(period),
            limit=limit,
        )
        return [] if raw is None else raw

    async def get_taker_buy_sell(
        self, symbol: str, period: str, limit: int = 30
    ) -> Any:
        typed = await self._validated_usdm_symbol(symbol)
        raw = await self._call(
            self._sdk_client.rest_api.taker_buy_sell_volume,
            symbol=typed,
            period=TakerBuySellVolumePeriodEnum(period),
            limit=limit,
        )
        return [] if raw is None else raw

    async def get_sentiment_ratios(
        self, symbol: str, period: str, limit: int = 30
    ) -> dict[str, Any]:
        return {
            "globalLongShortAccountRatio": await self.get_global_long_short(
                symbol, period, limit
            ),
            "topLongShortAccountRatio": await self.get_top_trader_accounts(
                symbol, period, limit
            ),
            "topLongShortPositionRatio": await self.get_top_trader_positions(
                symbol, period, limit
            ),
            "takerLongShortRatio": await self.get_taker_buy_sell(
                symbol, period, limit
            ),
        }

    async def get_mark_price(self, symbol: str) -> Any:
        typed = await self._validated_usdm_symbol(symbol)
        mark = await self._call(self._sdk_client.rest_api.mark_price, symbol=typed)
        if not isinstance(mark, (dict, list)):
            raise TypeError(f"Unsupported mark price response: {type(mark)!r}")
        return mark

    async def get_open_interest(self, symbol: str) -> Any:
        typed = await self._validated_usdm_symbol(symbol)
        open_interest = await self._call(
            self._sdk_client.rest_api.open_interest, symbol=typed
        )
        if not isinstance(open_interest, (dict, list)):
            raise TypeError(
                f"Unsupported open interest response: {type(open_interest)!r}"
            )
        return open_interest

    async def get_tradable_symbols(self) -> list[str]:
        info = await self.exchange_info()
        symbols = (
            info.get("symbols")
            if isinstance(info, Mapping)
            else getattr(info, "symbols", [])
        )
        out: list[str] = []
        for s in symbols or []:
            if isinstance(s, Mapping):
                status = s.get("status")
                ctype = s.get("contractType") or s.get("contract_type")
                qa = s.get("quoteAsset") or s.get("quote_asset")
                sym = s.get("symbol")
            else:
                status = getattr(s, "status", None)
                ctype = getattr(s, "contract_type", None)
                qa = getattr(s, "quote_asset", None)
                sym = getattr(s, "symbol", None)
            if status != "TRADING" or ctype != "PERPETUAL":
                continue
            if str(qa or "").upper() != "USDT":
                continue
            if sym:
                out.append(str(sym).upper())
        return sorted(out)

    async def get_tradfi_symbols(self) -> list[str]:
        info = await self.exchange_info()
        symbols = (
            info.get("symbols")
            if isinstance(info, Mapping)
            else getattr(info, "symbols", [])
        )
        out: list[str] = []
        for s in symbols or []:
            if isinstance(s, Mapping):
                status = s.get("status")
                ctype = s.get("contractType") or s.get("contract_type")
                sym = s.get("symbol")
            else:
                status = getattr(s, "status", None)
                ctype = getattr(s, "contract_type", None)
                sym = getattr(s, "symbol", None)
            if status != "TRADING" or ctype != "TRADIFI_PERPETUAL":
                continue
            if sym:
                out.append(str(sym).upper())
        return sorted(out)

    async def query_order(
        self,
        symbol: str,
        order_id: int | None = None,
        orig_client_order_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol)
        if order_id is None and not orig_client_order_id:
            raise ValueError("orderId or origClientOrderId required")
        rows = await self._signed_call_rows(
            self._sdk_client.rest_api.query_order,
            symbol=typed,
            order_id=order_id,
            orig_client_order_id=orig_client_order_id,
            recv_window=self.config.signed_recv_window_ms,
        )
        return rows[0] if rows else {}

    async def cancel_order(
        self,
        symbol: str,
        order_id: int | None = None,
        orig_client_order_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol)
        if order_id is None and not orig_client_order_id:
            raise ValueError("orderId or origClientOrderId required")
        rows = await self._signed_call_rows(
            self._sdk_client.rest_api.cancel_order,
            symbol=typed,
            order_id=order_id,
            orig_client_order_id=orig_client_order_id,
            recv_window=self.config.signed_recv_window_ms,
        )
        return rows[0] if rows else {}

    async def cancel_all_orders(self, symbol: str) -> dict[str, Any]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol)
        # cancel_all returns dict with code/msg? Use _call
        result = await self._signed_call_rows(
            self._sdk_client.rest_api.cancel_all_open_orders,
            symbol=typed,
            recv_window=self.config.signed_recv_window_ms,
        )
        # SDK returns list? Normalize
        if isinstance(result, list) and result:
            return result[0]
        return {"symbol": typed, "result": result}

    async def set_leverage(self, symbol: str, leverage: int) -> dict[str, Any]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol)
        if not 1 <= leverage <= MAX_ALLOWED_LEVERAGE:
            raise ValueError(f"leverage must be 1-{MAX_ALLOWED_LEVERAGE}")
        result = await self._signed_call(
            self._sdk_client.rest_api.change_initial_leverage,
            symbol=typed,
            leverage=leverage,
            recv_window=self.config.signed_recv_window_ms,
        )
        return dict(result) if isinstance(result, Mapping) else {"leverage": leverage}

    async def set_margin_type(self, symbol: str, margin_type: str) -> dict[str, Any]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol)
        from binance_sdk_derivatives_trading_usds_futures.rest_api.models.enums import (
            ChangeMarginTypeMarginTypeEnum,
        )

        try:
            mt = ChangeMarginTypeMarginTypeEnum(margin_type.upper())
        except Exception as exc:
            raise ValueError(f"Invalid marginType: {margin_type}") from exc
        result = await self._signed_call(
            self._sdk_client.rest_api.change_margin_type,
            symbol=typed,
            margin_type=mt,
            recv_window=self.config.signed_recv_window_ms,
        )
        return (
            dict(result) if isinstance(result, Mapping) else {"marginType": margin_type}
        )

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
        price_protect: bool = False,
        client_algo_id: str | None = None,
        reduce_only: bool | None = None,
    ) -> dict[str, Any]:
        """Place a conditional algo order for stop-loss / take-profit.

        Uses Binance ``POST /fapi/v1/algoOrder`` with ``algoType=CONDITIONAL``.
        Supported ``type`` values are ``STOP_MARKET`` (stop-loss) and
        ``TAKE_PROFIT_MARKET`` (take-profit). When ``close_position`` is True
        the order will close the entire position; quantity must not be sent in
        that mode. Otherwise quantity is required for a partial close.

        ``reduce_only`` is only ever sent as True for one-way partials.
        Whole-position orders and Hedge mode must omit the parameter
        entirely (the exchange rejects even an explicit false, -1106).
        """

        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol)
        from binance_sdk_derivatives_trading_usds_futures.rest_api.models.enums import (
            NewAlgoOrderAlgoTypeEnum,
            NewAlgoOrderClosePositionEnum,
            NewAlgoOrderPriceProtectEnum,
            NewAlgoOrderReduceOnlyEnum,
            NewAlgoOrderSideEnum,
            NewAlgoOrderTypeEnum,
            NewAlgoOrderWorkingTypeEnum,
        )

        try:
            side_e = NewAlgoOrderSideEnum(side.upper())
        except Exception as exc:
            raise ValueError(f"Invalid side: {side}") from exc
        try:
            type_e = NewAlgoOrderTypeEnum(type.upper())
        except Exception as exc:
            raise ValueError(f"Invalid type: {type}") from exc
        if type_e not in (
            NewAlgoOrderTypeEnum.STOP_MARKET,
            NewAlgoOrderTypeEnum.TAKE_PROFIT_MARKET,
        ):
            raise ValueError("type must be STOP_MARKET or TAKE_PROFIT_MARKET")
        try:
            trigger = float(Decimal(str(trigger_price)))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError("triggerPrice must be a decimal number") from exc
        if trigger <= 0:
            raise ValueError("triggerPrice must be greater than zero")
        trigger_text = await self._normalize_order_price(typed, str(trigger_price))
        assert trigger_text is not None
        trigger = float(Decimal(trigger_text))
        close_e = None
        if close_position is not None:
            close_e = (
                NewAlgoOrderClosePositionEnum.TRUE
                if close_position
                else NewAlgoOrderClosePositionEnum.FALSE
            )
        if close_position and quantity is not None:
            raise ValueError("quantity must not be sent with closePosition=true")
        if not close_position and quantity is None:
            raise ValueError("quantity is required when closePosition is false")
        qty_text = await self._normalize_order_quantity(typed, type_e, quantity)
        qty_f = float(Decimal(qty_text)) if qty_text else None
        try:
            working_e = NewAlgoOrderWorkingTypeEnum(working_type.upper())
        except Exception:
            working_e = NewAlgoOrderWorkingTypeEnum.MARK_PRICE
        price_protect_e = (
            NewAlgoOrderPriceProtectEnum.TRUE
            if price_protect
            else NewAlgoOrderPriceProtectEnum.FALSE
        )
        # None omits the parameter; only an explicit True is ever sent,
        # and only for one-way partials (see docstring).
        reduce_only_e = (
            NewAlgoOrderReduceOnlyEnum.TRUE if reduce_only is True else None
        )
        result = await self._signed_call(
            self._sdk_client.rest_api.new_algo_order,
            algo_type=NewAlgoOrderAlgoTypeEnum.CONDITIONAL,
            symbol=typed,
            side=side_e,
            type=type_e,
            trigger_price=trigger,
            quantity=qty_f,
            position_side=position_side.upper() if position_side else None,
            working_type=working_e,
            close_position=close_e,
            price_protect=price_protect_e,
            reduce_only=reduce_only_e,
            client_algo_id=self._validate_client_id(client_algo_id, "clientAlgoId"),
            recv_window=self.config.signed_recv_window_ms,
        )
        return dict(result) if isinstance(result, Mapping) else result

    @staticmethod
    def _positive_decimal_text(value: str, field: str) -> str:
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"{field} must be a decimal number") from exc
        if not number.is_finite() or number <= 0:
            raise ValueError(f"{field} must be greater than zero")
        return format(number, "f")

    @classmethod
    def _symbol_filters(cls, info: Any, symbol: str) -> dict[str, dict[str, Any]]:
        normalized = cls._jsonable(info)
        symbols = (
            normalized.get("symbols", []) if isinstance(normalized, Mapping) else []
        )
        for row in symbols:
            if (
                not isinstance(row, Mapping)
                or str(row.get("symbol", "")).upper() != symbol
            ):
                continue
            filters: dict[str, dict[str, Any]] = {}
            for item in row.get("filters", []) or []:
                if isinstance(item, Mapping) and item.get("filterType"):
                    filters[str(item["filterType"])] = dict(item)
            return filters
        raise ValueError(f"No exchange filters found for {symbol}")

    async def _normalize_order_quantity(
        self, symbol: str, order_type: Any, quantity: str | None
    ) -> str | None:
        if quantity is None:
            return None
        quantity_text = self._positive_decimal_text(quantity, "quantity")
        info = await self.exchange_info()
        filters = self._symbol_filters(info, symbol)
        lot_filter = filters.get(
            "MARKET_LOT_SIZE"
            if getattr(order_type, "value", order_type) == "MARKET"
            else "LOT_SIZE"
        ) or filters.get("LOT_SIZE")
        if lot_filter is None:
            raise ValueError(f"No quantity filter found for {symbol}")
        try:
            value = Decimal(quantity_text)
            step = Decimal(str(lot_filter.get("stepSize", "0")))
            minimum = Decimal(str(lot_filter.get("minQty", "0")))
            maximum = Decimal(str(lot_filter.get("maxQty", "0")))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid quantity filter for {symbol}") from exc
        if not step.is_finite() or step <= 0:
            raise ValueError(f"Invalid quantity step for {symbol}")
        aligned = (value / step).to_integral_value(rounding=ROUND_DOWN) * step
        if aligned <= 0 or (minimum > 0 and aligned < minimum):
            raise ValueError(
                f"quantity is below minQty after step alignment for {symbol}"
            )
        if maximum > 0 and aligned > maximum:
            raise ValueError(f"quantity exceeds maxQty for {symbol}")
        return format(aligned, "f")

    async def _normalize_order_price(
        self, symbol: str, price: str | None
    ) -> str | None:
        if price is None:
            return None
        price_text = self._positive_decimal_text(price, "price")
        info = await self.exchange_info()
        price_filter = self._symbol_filters(info, symbol).get("PRICE_FILTER")
        if price_filter is None:
            raise ValueError(f"No price filter found for {symbol}")
        try:
            value = Decimal(price_text)
            tick = Decimal(str(price_filter.get("tickSize", "0")))
            minimum = Decimal(str(price_filter.get("minPrice", "0")))
            maximum = Decimal(str(price_filter.get("maxPrice", "0")))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid price filter for {symbol}") from exc
        if not tick.is_finite() or tick <= 0:
            raise ValueError(f"Invalid price tick for {symbol}")
        aligned = (value / tick).to_integral_value(rounding=ROUND_DOWN) * tick
        if aligned <= 0 or (minimum > 0 and aligned < minimum):
            raise ValueError(
                f"price is below minPrice after tick alignment for {symbol}"
            )
        if maximum > 0 and aligned > maximum:
            raise ValueError(f"price exceeds maxPrice for {symbol}")
        return format(aligned, "f")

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
    ) -> dict[str, Any]:
        self._require_signed_credentials()
        from binance_sdk_derivatives_trading_usds_futures.rest_api.models.enums import (
            NewOrderReduceOnlyEnum,
            NewOrderSideEnum,
            NewOrderTimeInForceEnum,
            NewOrderTypeEnum,
        )

        typed = await self._validated_usdm_symbol(symbol)
        try:
            side_e = NewOrderSideEnum(side.upper())
        except Exception as exc:
            raise ValueError(f"Invalid side: {side}") from exc
        try:
            type_e = NewOrderTypeEnum(type.upper())
        except Exception as exc:
            raise ValueError(f"Invalid type: {type}") from exc
        tif_e = None
        if time_in_force:
            try:
                tif_e = NewOrderTimeInForceEnum(time_in_force.upper())
            except Exception as exc:
                raise ValueError(f"Invalid timeInForce: {time_in_force}") from exc
        elif type_e == NewOrderTypeEnum.LIMIT:
            tif_e = NewOrderTimeInForceEnum.GTC

        reduce_only_e = None
        if reduce_only is not None:
            reduce_only_e = (
                NewOrderReduceOnlyEnum.TRUE
                if reduce_only
                else NewOrderReduceOnlyEnum.FALSE
            )

        if type_e == NewOrderTypeEnum.MARKET and not quantity:
            raise ValueError("MARKET requires quantity")
        if type_e == NewOrderTypeEnum.LIMIT and (not quantity or not price):
            raise ValueError("LIMIT requires quantity and price")

        quantity = await self._normalize_order_quantity(typed, type_e, quantity)
        price = await self._normalize_order_price(typed, price)
        client_oid = self._validate_client_id(client_order_id, "clientOrderId")
        result = await self._signed_call(
            self._sdk_client.rest_api.new_order,
            symbol=typed,
            side=side_e,
            type=type_e,
            quantity=quantity,
            price=price,
            position_side=position_side.upper() if position_side else None,
            time_in_force=tif_e,
            reduce_only=reduce_only_e,
            new_client_order_id=client_oid,
            recv_window=self.config.signed_recv_window_ms,
        )
        return dict(result) if isinstance(result, Mapping) else {"result": result}

    async def modify_order(
        self,
        symbol: str,
        order_id: int,
        side: str,
        quantity: str | None = None,
        price: str | None = None,
    ) -> dict[str, Any]:
        self._require_signed_credentials()
        from binance_sdk_derivatives_trading_usds_futures.rest_api.models.enums import (
            ModifyOrderSideEnum,
        )

        typed = await self._validated_usdm_symbol(symbol)
        try:
            side_e = ModifyOrderSideEnum(side.upper())
        except Exception as exc:
            raise ValueError(f"Invalid side: {side}") from exc
        if not quantity and not price:
            raise ValueError("quantity or price required")
        if quantity is None or price is None:
            raise ValueError("Both quantity and price are required")
        qty_text = await self._normalize_order_quantity(typed, "LIMIT", quantity)
        price_text = await self._normalize_order_price(typed, price)
        result = await self._signed_call(
            self._sdk_client.rest_api.modify_order,
            symbol=typed,
            side=side_e,
            quantity=qty_text,
            price=price_text,
            order_id=order_id,
            recv_window=self.config.signed_recv_window_ms,
        )
        return dict(result) if isinstance(result, Mapping) else {"result": result}

    async def current_algo_open_orders(
        self, symbol: str | None = None
    ) -> list[dict[str, Any]]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol) if symbol else None
        return await self._signed_call_rows(
            self._sdk_client.rest_api.current_all_algo_open_orders,
            symbol=typed,
            recv_window=self.config.signed_recv_window_ms,
        )

    async def cancel_algo_order(
        self, algo_id: int | None = None, client_algo_id: str | None = None
    ) -> dict[str, Any]:
        self._require_signed_credentials()
        if algo_id is None and not client_algo_id:
            raise ValueError("algoId or clientAlgoId required")
        result = await self._signed_call(
            self._sdk_client.rest_api.cancel_algo_order,
            algo_id=algo_id,
            client_algo_id=client_algo_id,
            recv_window=self.config.signed_recv_window_ms,
        )
        return dict(result) if isinstance(result, Mapping) else result

    async def cancel_all_algo_orders(self, symbol: str) -> dict[str, Any]:
        self._require_signed_credentials()
        typed = await self._validated_usdm_symbol(symbol)
        result = await self._signed_call(
            self._sdk_client.rest_api.cancel_all_algo_open_orders,
            symbol=typed,
            recv_window=self.config.signed_recv_window_ms,
        )
        return dict(result) if isinstance(result, Mapping) else result

    async def close(self) -> None:
        """Close the SDK's underlying requests session."""

        session = getattr(self._sdk_client.rest_api, "_session", None)
        close_method = getattr(session, "close", None)
        if callable(close_method):
            await asyncio.to_thread(close_method)
