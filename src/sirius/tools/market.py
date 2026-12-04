"""Market tools (read-only; K-line reads share the cache)."""

from __future__ import annotations

from typing import Any

from sirius.tools import indicators as calc

from .kline_cache import normalize_rows
from .registry import ToolContext, ToolParam, ToolResult, tool

_INTERVALS = [
    "1m",
    "3m",
    "5m",
    "15m",
    "30m",
    "1h",
    "2h",
    "4h",
    "6h",
    "8h",
    "12h",
    "1d",
    "3d",
    "1w",
    "1M",
]


@tool(
    code="get_tradable_symbols",
    description="Liquid USDT perpetual candidates with 24h stats, filtered, quoteVolume desc. Rows flagged isTradFi=true are equity-linked perpetuals, exempt from the volume filter.",
    params=[],
    concurrency_safe=True,
)
async def get_tradable_symbols(args: dict[str, Any], ctx: ToolContext) -> Any:
    _ = args
    deps = ctx.require_deps()
    client = deps.client
    min_avg = deps.min_avg_trade_value_usd
    if min_avg < 0:
        min_avg = 0
    tradfi_enabled = getattr(deps, "tradfi_enabled", True)
    # The mapping is always resolved (same exchange_info call weight) so
    # disabled TradFi names are excluded rather than leaking into
    # the mainstream lane.
    try:
        tradfi = await client.get_tradfi_symbols()
    except Exception:
        tradfi = []
    if not isinstance(tradfi, list):
        tradfi = []
    tradfi_set = {
        str(s).strip().upper() for s in tradfi if isinstance(s, str) and s.strip()
    }
    symbols = await client.get_tradable_symbols()
    perp = [str(s).strip().upper() for s in symbols if isinstance(s, str) and s.strip()]
    try:
        tickers = await client.get_ticker_24hr()
    except Exception:
        tickers = []
    if not isinstance(tickers, list):
        tickers = [tickers] if isinstance(tickers, dict) else []
    ticker_map = {
        str(t.get("symbol") or "").upper(): t for t in tickers if isinstance(t, dict)
    }

    def _row(sym: str) -> dict[str, Any]:
        tick = ticker_map.get(sym)
        quote_vol_f = 0.0
        quote_vol_s = "0"
        last_price_s = "0"
        chg_pct_s = "0"
        count = 0
        if isinstance(tick, dict):
            raw_qv = tick.get("quoteVolume")
            if raw_qv is not None and str(raw_qv).strip() != "":
                quote_vol_s = str(raw_qv).strip()
                try:
                    quote_vol_f = float(quote_vol_s)
                except (TypeError, ValueError):
                    quote_vol_f = 0.0
                    quote_vol_s = "0"
            raw_last = tick.get("lastPrice", tick.get("last_price"))
            if raw_last is not None and str(raw_last).strip() != "":
                last_price_s = str(raw_last).strip()
            raw_chg = tick.get("priceChangePercent", tick.get("priceChange"))
            if raw_chg is not None and str(raw_chg).strip() != "":
                chg_pct_s = str(raw_chg).strip()
            try:
                count = int(tick.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
        avg = quote_vol_f / count if count else 0.0
        return {
            "symbol": sym,
            "lastPrice": last_price_s,
            "priceChangePercent": chg_pct_s,
            "quoteVolume": quote_vol_s,
            "avgTradeValue": round(avg, 2),
            "isTradFi": sym in tradfi_set,
        }

    def _exact_avg(sym: str) -> float:
        tick = ticker_map.get(sym)
        if not isinstance(tick, dict):
            return 0.0
        try:
            qv = float(str(tick.get("quoteVolume") or 0))
            cnt = int(tick.get("count") or 0)
            return qv / cnt if cnt else 0.0
        except (TypeError, ValueError):
            return 0.0

    mainstream_rows: list[dict[str, Any]] = []
    for sym in perp:
        if sym in tradfi_set:
            continue
        if min_avg == 0 or _exact_avg(sym) >= min_avg:
            mainstream_rows.append(_row(sym))
    tradfi_rows = [_row(sym) for sym in tradfi_set] if tradfi_enabled else []
    # Fallback: filter wiped everything but pool is non-empty -> show
    # unfiltered pool so scan never dead-ends; AI can see low avgTradeValue.
    if min_avg > 0 and not mainstream_rows and perp:
        mainstream_rows = [_row(sym) for sym in perp if sym not in tradfi_set]
    out = tradfi_rows + mainstream_rows

    def _qv(r: dict[str, Any]) -> float:
        try:
            return float(str(r.get("quoteVolume") or 0))
        except (TypeError, ValueError):
            return 0.0

    out.sort(key=lambda r: (-_qv(r), str(r.get("symbol") or "")))
    return out


@tool(
    code="get_klines",
    description="Klines. Row: [openTime,open,high,low,close,volume,closeTime,quoteVolume,trades,takerBase,takerQuote,ignore]. Omit startTime/endTime for recent window.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT; must be exact symbol from get_tradable_symbols",
            required=True,
        ),
        ToolParam(
            name="interval",
            type="string",
            description="Kline interval",
            required=True,
            enums=_INTERVALS,
        ),
        ToolParam(
            name="limit", type="integer", description="Count, default 100, max 1500"
        ),
        ToolParam(
            name="startTime",
            type="integer",
            description="Range start in ms epoch, optional",
        ),
        ToolParam(
            name="endTime",
            type="integer",
            description="Range end in ms epoch, optional",
        ),
    ],
    concurrency_safe=True,
)
async def get_klines(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    interval = args.get("interval")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    if not interval or not str(interval).strip():
        return ToolResult.fail("VALIDATION_ERROR: interval is required")
    raw_limit = args.get("limit", 100)
    if isinstance(raw_limit, bool) or (
        isinstance(raw_limit, float) and not raw_limit.is_integer()
    ):
        return ToolResult.fail("VALIDATION_ERROR: limit must be an integer")
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        return ToolResult.fail("VALIDATION_ERROR: limit must be an integer")
    limit = max(1, min(1500, limit))
    start_ms = _opt_ms(args.get("startTime"), "startTime")
    if isinstance(start_ms, ToolResult):
        return start_ms
    end_ms = _opt_ms(args.get("endTime"), "endTime")
    if isinstance(end_ms, ToolResult):
        return end_ms
    if start_ms is not None and end_ms is not None and end_ms <= start_ms:
        return ToolResult.fail("VALIDATION_ERROR: endTime must be after startTime")
    deps = ctx.require_deps()
    sym_u = str(symbol).strip().upper()
    interval_s = str(interval).strip()
    if start_ms is None and end_ms is None:
        data = await deps.cache.get(sym_u, interval_s, limit)
        return [list(row) for row in data.rows[-limit:]]
    # Ranged query: bypass the recent-window cache, one uncached fetch.
    raw = await deps.client.klines(
        sym_u, interval_s, start_time=start_ms, end_time=end_ms, limit=limit
    )
    rows = normalize_rows(raw if isinstance(raw, list) else []).rows
    return [list(row) for row in rows[-limit:]]


def _opt_ms(value: Any, field: str) -> int | None | ToolResult:
    """Optional ms-epoch param: None when omitted, fail fast when malformed."""
    if value is None:
        return None
    if isinstance(value, bool) or (
        isinstance(value, float) and not value.is_integer()
    ):
        return ToolResult.fail(f"VALIDATION_ERROR: {field} must be ms epoch integer")
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return ToolResult.fail(f"VALIDATION_ERROR: {field} must be ms epoch integer")
    if ms <= 0:
        return ToolResult.fail(f"VALIDATION_ERROR: {field} must be positive")
    return ms


@tool(
    code="get_server_time",
    description="Binance server time in ms epoch.",
    params=[],
    concurrency_safe=True,
)
async def get_server_time(args: dict[str, Any], ctx: ToolContext) -> Any:
    _ = args
    try:
        ms = await ctx.require_deps().client.server_time()
    except Exception as exc:
        return ToolResult.fail(str(exc) or exc.__class__.__name__)
    if isinstance(ms, bool) or not isinstance(ms, (int, float)):
        return ToolResult.fail("VALIDATION_ERROR: bad server time")
    return {"serverTime": int(ms)}


@tool(
    code="convert_time",
    description="Convert between ms epoch and UTC datetime.",
    params=[
        ToolParam(
            name="mode",
            type="string",
            description="Direction",
            required=True,
            enums=["ms_to_datetime", "datetime_to_ms"],
        ),
        ToolParam(
            name="value",
            type="string",
            description="Ms integer text or UTC datetime (YYYY-MM-DD[THH:MM:SS])",
            required=True,
        ),
    ],
    concurrency_safe=True,
)
async def convert_time(args: dict[str, Any], ctx: ToolContext) -> Any:
    from datetime import datetime, timezone

    _ = ctx
    mode = args.get("mode")
    value = args.get("value")
    if mode not in ("ms_to_datetime", "datetime_to_ms"):
        return ToolResult.fail("VALIDATION_ERROR: mode illegal")
    text = str(value).strip() if isinstance(value, str) else ""
    if not text:
        return ToolResult.fail("VALIDATION_ERROR: value is required")
    if mode == "ms_to_datetime":
        try:
            ms = int(text)
        except (TypeError, ValueError):
            return ToolResult.fail("VALIDATION_ERROR: value must be ms integer")
        if ms <= 0:
            return ToolResult.fail("VALIDATION_ERROR: value must be positive")
        try:
            moment = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return ToolResult.fail("VALIDATION_ERROR: ms out of range")
        return {"mode": mode, "result": moment.strftime("%Y-%m-%dT%H:%M:%SZ")}
    body = text[:-1] + " " if text.endswith(("Z", "z")) else text
    body = body.replace("T", " ").strip()
    dt: datetime | None = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(body, fmt).replace(tzinfo=timezone.utc)
            break
        except ValueError:
            continue
    if dt is None:
        return ToolResult.fail(
            "VALIDATION_ERROR: use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS (UTC)"
        )
    return {"mode": mode, "result": int(dt.timestamp() * 1000)}


def _indicator_params() -> list[ToolParam]:
    return [
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT; must be exact symbol from get_tradable_symbols",
            required=True,
        ),
        ToolParam(
            name="interval",
            type="string",
            description="Kline interval, default 1h",
            enums=_INTERVALS,
        ),
        ToolParam(
            name="limit",
            type="integer",
            description="Points, 10-1000, default 100",
        ),
    ]


async def _indicator_prep(
    args: dict[str, Any], ctx: ToolContext
) -> tuple[Any, str, str, int] | ToolResult:
    symbol = args.get("symbol")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    raw_interval = args.get("interval")
    if raw_interval is None:
        interval = "1h"
    elif not isinstance(raw_interval, str) or not raw_interval.strip():
        return ToolResult.fail("VALIDATION_ERROR: interval is required")
    else:
        interval = raw_interval.strip()
    raw_limit = args.get("limit", 100)
    if raw_limit is None:
        keep = 100
    else:
        if isinstance(raw_limit, bool) or (
            isinstance(raw_limit, float) and not raw_limit.is_integer()
        ):
            return ToolResult.fail("VALIDATION_ERROR: limit must be an integer")
        try:
            keep = int(raw_limit)
        except (TypeError, ValueError):
            return ToolResult.fail("VALIDATION_ERROR: limit must be an integer")
    keep = max(10, min(1000, keep))
    sym = str(symbol).strip().upper()
    data = await ctx.require_deps().cache.get(sym, interval, max(120, keep + 40))
    if not data.closes:
        return ToolResult.fail("VALIDATION_ERROR: no klines returned")
    return data, sym, interval, keep


@tool(
    code="calc_rsi",
    description="RSI(14) sequence.",
    params=_indicator_params(),
    concurrency_safe=True,
)
async def calc_rsi(args: dict[str, Any], ctx: ToolContext) -> Any:
    prep = await _indicator_prep(args, ctx)
    if isinstance(prep, ToolResult):
        return prep
    data, sym, interval, keep = prep
    values = calc.rsi_series(list(data.closes), calc.RSI_PERIOD, keep)
    latest = values[-1] if values else None
    return {
        "symbol": sym,
        "interval": interval,
        "values": values,
        "latest": latest,
        "zone": calc.rsi_zone(latest),
    }


@tool(
    code="calc_atr",
    description="ATR(14) sequence.",
    params=_indicator_params(),
    concurrency_safe=True,
)
async def calc_atr(args: dict[str, Any], ctx: ToolContext) -> Any:
    prep = await _indicator_prep(args, ctx)
    if isinstance(prep, ToolResult):
        return prep
    data, sym, interval, keep = prep
    values = calc.atr_series([list(row) for row in data.rows], calc.ATR_PERIOD, keep)
    return {
        "symbol": sym,
        "interval": interval,
        "values": values,
        "latest": values[-1] if values else None,
    }


@tool(
    code="calc_boll",
    description="BOLL(20,2) sequence.",
    params=_indicator_params(),
    concurrency_safe=True,
)
async def calc_boll(args: dict[str, Any], ctx: ToolContext) -> Any:
    prep = await _indicator_prep(args, ctx)
    if isinstance(prep, ToolResult):
        return prep
    data, sym, interval, keep = prep
    values = calc.boll_series(
        list(data.closes), calc.BOLL_PERIOD, calc.BOLL_MULT, keep
    )
    return {
        "symbol": sym,
        "interval": interval,
        "values": values,
        "latest": values[-1] if values else None,
    }


@tool(
    code="calc_ema",
    description="EMA(20) sequence.",
    params=_indicator_params(),
    concurrency_safe=True,
)
async def calc_ema(args: dict[str, Any], ctx: ToolContext) -> Any:
    prep = await _indicator_prep(args, ctx)
    if isinstance(prep, ToolResult):
        return prep
    data, sym, interval, keep = prep
    closes = list(data.closes)
    values = calc.ema_series(closes, calc.EMA_PERIOD, keep)
    latest = values[-1] if values else None
    if closes and latest is not None:
        position: str | None = "ABOVE" if round(closes[-1], 8) > latest else "BELOW"
    else:
        position = None
    return {
        "symbol": sym,
        "interval": interval,
        "values": values,
        "latest": latest,
        "position": position,
    }


@tool(
    code="calc_macd",
    description="MACD(12,26,9) sequences.",
    params=_indicator_params(),
    concurrency_safe=True,
)
async def calc_macd(args: dict[str, Any], ctx: ToolContext) -> Any:
    prep = await _indicator_prep(args, ctx)
    if isinstance(prep, ToolResult):
        return prep
    data, sym, interval, keep = prep
    dif, dea, hist = calc.macd_triple(list(data.closes), keep)
    values = [
        {"dif": d, "dea": e, "hist": h}
        for d, e, h in zip(dif, dea, hist, strict=True)
    ]
    return {
        "symbol": sym,
        "interval": interval,
        "values": values,
        "latest": values[-1] if values else None,
    }


@tool(
    code="calc_obv",
    description="OBV sequence.",
    params=_indicator_params(),
    concurrency_safe=True,
)
async def calc_obv(args: dict[str, Any], ctx: ToolContext) -> Any:
    prep = await _indicator_prep(args, ctx)
    if isinstance(prep, ToolResult):
        return prep
    data, sym, interval, keep = prep
    values = calc.obv_series(list(data.closes), list(data.volumes), keep)
    return {
        "symbol": sym,
        "interval": interval,
        "values": values,
        "latest": values[-1] if values else None,
    }


@tool(
    code="get_ticker_24hr",
    description="24hr ticker statistics. Omit symbol for all (large payload).",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT",
        )
    ],
    concurrency_safe=True,
)
async def get_ticker_24hr(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    if symbol is None:
        pass
    elif not isinstance(symbol, str) or not symbol.strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    else:
        symbol = symbol.strip().upper()
    return await ctx.require_deps().client.get_ticker_24hr(symbol)


_RATIO_PERIODS = ["5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"]


def _ratio_params() -> list[ToolParam]:
    return [
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT",
            required=True,
        ),
        ToolParam(
            name="period",
            type="string",
            description="Period",
            required=True,
            enums=_RATIO_PERIODS,
        ),
        ToolParam(
            name="limit", type="integer", description="Count, default 30, max 500"
        ),
    ]


async def _ratio_prep(
    args: dict[str, Any], ctx: ToolContext
) -> tuple[str, str, int] | ToolResult:
    symbol = args.get("symbol")
    period = args.get("period")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    if not period or not str(period).strip():
        return ToolResult.fail("VALIDATION_ERROR: period is required")
    raw_limit = args.get("limit", 30)
    if raw_limit is None:
        limit = 30
    else:
        if isinstance(raw_limit, bool) or (
            isinstance(raw_limit, float) and not raw_limit.is_integer()
        ):
            return ToolResult.fail("VALIDATION_ERROR: limit must be an integer")
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            return ToolResult.fail("VALIDATION_ERROR: limit must be an integer")
    limit = max(1, min(500, limit))
    return str(symbol).strip().upper(), str(period).strip(), limit


@tool(
    code="get_global_long_short",
    description="Global long/short account ratio.",
    params=_ratio_params(),
    concurrency_safe=True,
)
async def get_global_long_short(args: dict[str, Any], ctx: ToolContext) -> Any:
    prep = await _ratio_prep(args, ctx)
    if isinstance(prep, ToolResult):
        return prep
    sym, period, limit = prep
    return await ctx.require_deps().client.get_global_long_short(sym, period, limit)


@tool(
    code="get_top_trader_accounts",
    description="Top-trader long/short account ratio.",
    params=_ratio_params(),
    concurrency_safe=True,
)
async def get_top_trader_accounts(args: dict[str, Any], ctx: ToolContext) -> Any:
    prep = await _ratio_prep(args, ctx)
    if isinstance(prep, ToolResult):
        return prep
    sym, period, limit = prep
    return await ctx.require_deps().client.get_top_trader_accounts(sym, period, limit)


@tool(
    code="get_top_trader_positions",
    description="Top-trader long/short position ratio.",
    params=_ratio_params(),
    concurrency_safe=True,
)
async def get_top_trader_positions(args: dict[str, Any], ctx: ToolContext) -> Any:
    prep = await _ratio_prep(args, ctx)
    if isinstance(prep, ToolResult):
        return prep
    sym, period, limit = prep
    return await ctx.require_deps().client.get_top_trader_positions(sym, period, limit)


@tool(
    code="get_taker_buy_sell",
    description="Taker buy/sell volume ratio.",
    params=_ratio_params(),
    concurrency_safe=True,
)
async def get_taker_buy_sell(args: dict[str, Any], ctx: ToolContext) -> Any:
    prep = await _ratio_prep(args, ctx)
    if isinstance(prep, ToolResult):
        return prep
    sym, period, limit = prep
    return await ctx.require_deps().client.get_taker_buy_sell(sym, period, limit)


@tool(
    code="get_mark_price",
    description="Mark price and funding rate.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT",
            required=True,
        )
    ],
    concurrency_safe=True,
)
async def get_mark_price(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    return await ctx.require_deps().client.get_mark_price(
        str(symbol).strip().upper()
    )


@tool(
    code="get_open_interest",
    description="Current open interest.",
    params=[
        ToolParam(
            name="symbol",
            type="string",
            description="Trading pair, e.g. BTCUSDT",
            required=True,
        )
    ],
    concurrency_safe=True,
)
async def get_open_interest(args: dict[str, Any], ctx: ToolContext) -> Any:
    symbol = args.get("symbol")
    if not symbol or not str(symbol).strip():
        return ToolResult.fail("VALIDATION_ERROR: symbol is required")
    return await ctx.require_deps().client.get_open_interest(
        str(symbol).strip().upper()
    )
