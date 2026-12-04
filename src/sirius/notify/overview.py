"""Scheduled account overview card (positions, orders, realized PnL).

Ported from sirius-1 ``interfaces/feishu/overview.py``: gather balances,
positions, open orders, 24h tickers and income windows, then render a
Feishu card. Numbers are best-effort; any failing leg degrades to blank.
"""

from __future__ import annotations

import asyncio
import datetime as _dt
import logging
from typing import Any

logger = logging.getLogger(__name__)


async def _gather(binance_client: Any) -> tuple[Any, ...]:
    bal_rows = await binance_client.get_balance("USDT")
    bal = {"balance": 0.0, "available_balance": 0.0}
    for row in bal_rows if isinstance(bal_rows, list) else []:
        if not isinstance(row, dict):
            continue
        if str(row.get("asset", "")).upper() == "USDT":
            bal["balance"] = float(
                row.get("balance") or row.get("walletBalance") or 0
            )
            bal["available_balance"] = float(
                row.get("availableBalance")
                or row.get("available_balance")
                or row.get("maxWithdrawAmount")
                or 0
            )
            break
    pos_list = await binance_client.get_position()
    positions = {"positions": pos_list if isinstance(pos_list, list) else []}
    orders = await binance_client.get_open_orders()
    orders = orders if isinstance(orders, list) else []
    now = _dt.datetime.now()
    now_utc = _dt.datetime.now(_dt.timezone.utc)
    day_start = int(
        _dt.datetime(
            now_utc.year, now_utc.month, now_utc.day, tzinfo=_dt.timezone.utc
        ).timestamp()
        * 1000
    )
    realized = 0.0
    for kind in ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE"):
        try:
            rows = await binance_client.income(
                day_start,
                int(_dt.datetime.now(_dt.timezone.utc).timestamp() * 1000),
                limit=1000,
            )
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, dict):
                    continue
                if str(row.get("incomeType") or row.get("income_type")) == kind:
                    realized += float(row.get("income") or 0)
        except Exception:
            pass
    y_start = day_start - 86400000
    realized_yesterday = 0.0
    for kind in ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE"):
        try:
            rows = await binance_client.income(y_start, day_start - 1, limit=1000)
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, dict):
                    continue
                if str(row.get("incomeType") or row.get("income_type")) == kind:
                    realized_yesterday += float(row.get("income") or 0)
        except Exception:
            pass
    uniq_syms = list(
        dict.fromkeys(
            [
                str(p.get("symbol") or "")
                for p in positions.get("positions", [])
                if isinstance(p, dict) and p.get("symbol")
            ]
            + [
                str(o.get("symbol") or "")
                for o in orders
                if isinstance(o, dict) and o.get("symbol")
            ]
        )
    )
    ticker_map: dict[str, float] = {}
    if uniq_syms:
        try:
            results = await asyncio.gather(
                *[binance_client.get_ticker_24hr(s) for s in uniq_syms],
                return_exceptions=True,
            )
            for sym, res in zip(uniq_syms, results):
                if isinstance(res, Exception):
                    continue
                if isinstance(res, list):
                    res = res[0] if res else {}
                if not isinstance(res, dict):
                    continue
                value = res.get("priceChangePercent") or res.get(
                    "price_change_percent"
                )
                try:
                    if value is not None:
                        ticker_map[sym] = float(value)
                except (TypeError, ValueError):
                    pass
        except Exception as exc:
            logger.debug("24h ticker 拉取失败: %s", exc)
    leverage_map: dict[str, Any] = {}
    for pos in positions.get("positions", []) or []:
        if not isinstance(pos, dict):
            continue
        sym = str(pos.get("symbol") or "")
        lev = pos.get("leverage")
        if sym and lev is not None:
            leverage_map[sym] = lev
    missing = [s for s in uniq_syms if s not in leverage_map]
    if missing:
        for sym in missing:
            try:
                cfg = await binance_client.get_symbol_config(sym)
                if isinstance(cfg, list) and cfg and isinstance(cfg[0], dict):
                    lev = cfg[0].get("leverage")
                    if lev:
                        leverage_map[sym] = lev
            except Exception:
                continue
    return (
        bal,
        positions,
        orders,
        now,
        realized,
        realized_yesterday,
        ticker_map,
        leverage_map,
    )


def _fnum(value: Any, default: float = 0.0) -> float:
    try:
        if value in (None, "", "?"):
            return default
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _pos_notional(pos: dict[str, Any], amt: float, mark: float) -> float:
    """名义价值: 优先用交易所返回的 notional, 回退到 |amt|*mark。"""
    for key in ("notional", "Notional"):
        raw = pos.get(key)
        if raw in (None, ""):
            continue
        try:
            n = abs(float(raw))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if n > 0:
            return n
    return abs(amt) * mark


def _pos_margin(pos: dict[str, Any], notional: float, lev_f: float) -> float:
    """实际保证金口径 (与交易所 App 一致, 不随浮盈亏浮动):

    - 逐仓: 用 isolatedWallet (用户实际划转的保证金, 固定值)。
      之前的 isolatedMargin = wallet + unreal, 亏损时会变小、
      盈利时会变大, 所以通知比实际小/大。
    - 兼容只有 isolatedMargin 的老数据: wallet ≈ isolatedMargin - unreal。
    - 全仓: isolatedWallet 为 0, 用 positionInitialMargin/initialMargin
      (= notional/leverage, 全仓共用钱包所以按占用口径展示)。
    - 兜底: notional/leverage, 最后才是 isolatedMargin。
    """
    for key in ("isolatedWallet", "isolated_wallet", "isolatedwallet"):
        raw = pos.get(key)
        if raw in (None, ""):
            continue
        try:
            w = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if w != 0:
            return abs(w)
    # 老数据没有 isolatedWallet 时, 用 isolatedMargin - unreal 反推实际投入。
    _iso_raw: float | None = None
    for key in ("isolatedMargin", "isolated_margin"):
        raw = pos.get(key)
        if raw in (None, ""):
            continue
        try:
            _iso_raw = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        break
    if _iso_raw is not None and _iso_raw != 0:
        _unreal = _fnum(pos.get("unRealizedProfit", pos.get("unrealizedProfit")))
        _wallet_est = _iso_raw - _unreal
        if _wallet_est > 0:
            return abs(_wallet_est)
    for key in (
        "positionInitialMargin",
        "position_initial_margin",
        "positioninitialmargin",
        "initialMargin",
        "initial_margin",
    ):
        raw = pos.get(key)
        if raw in (None, ""):
            continue
        try:
            m = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if m != 0:
            return abs(m)
    if notional and lev_f:
        try:
            if lev_f != 0:
                return abs(notional / lev_f)
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    if _iso_raw is not None:
        return abs(_iso_raw)
    return 0.0


def _pos_leverage(pos: dict[str, Any], sym: str, leverage_map: dict[str, Any]) -> float:
    raw = pos.get("leverage")
    if raw in (None, "", "?"):
        raw = (leverage_map or {}).get(sym)
    try:
        if raw in (None, "", "?"):
            return 0.0
        return float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _overview_card(
    bal: dict[str, Any],
    positions: dict[str, Any],
    orders: list[dict[str, Any]],
    realized: float,
    title: str,
    realized_yesterday: float = 0,
    ticker_map: dict[str, float] | None = None,
    leverage_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    balance = bal.get("balance") or 0
    available = bal.get("available_balance") or 0
    pos_rows = [
        p
        for p in positions.get("positions", [])
        if isinstance(p, dict)
        and abs(float(p.get("positionAmt") or p.get("position_amt") or 0)) > 0
    ]
    unreal = sum(
        float(
            p.get("unRealizedProfit") or p.get("unrealizedProfit") or 0
        )
        for p in pos_rows
    )
    pos_rows.sort(
        key=lambda p: float(
            p.get("unRealizedProfit") or p.get("unrealizedProfit") or 0
        ),
        reverse=True,
    )
    net = balance + unreal
    # 先算每仓的名义价值/实际保证金, 总计 = 分项求和 (保证总数与分项一致)。
    _notionals: list[float] = []
    _margins: list[float] = []
    _lev_map = leverage_map or {}
    for p in pos_rows:
        _amt = abs(_fnum(p.get("positionAmt", p.get("position_amt"))))
        _mark = _fnum(p.get("markPrice", p.get("mark_price")))
        _not = _pos_notional(p, _amt, _mark)
        _sym0 = str(p.get("symbol") or "")
        _lev0 = _pos_leverage(p, _sym0, _lev_map) or 1.0
        _notionals.append(_not)
        _margins.append(_pos_margin(p, _not, _lev0))
    margin_total = sum(_margins)
    market_total = sum(_notionals)

    def _pct(value: float, colored: bool = False) -> str:
        if not net:
            return ""
        pct = value / net * 100
        if colored:
            color = "red" if pct >= 0 else "green"
            return f" (<font color='{color}'>{pct:+.1f}%</font>)"
        return f" ({pct:.1f}%)"

    def _pnl(value: float) -> str:
        color = "red" if value >= 0 else "green"
        return f"<font color='{color}'>{value:+.2f}</font> USDT"

    metrics = [
        ("余额", f"{balance:.2f} U"),
        ("净值", f"{net:.2f} U"),
        ("总市值", f"{market_total:.1f} U{_pct(market_total)}"),
        ("总保证金", f"{margin_total:.2f} U{_pct(margin_total)}"),
        ("可用", f"{available:.2f} U"),
        ("昨日已实现", f"{_pnl(realized_yesterday)}"
         f"{_pct(realized_yesterday, colored=True)}"),
        ("未实现", f"{_pnl(unreal)}{_pct(unreal, colored=True)}"),
        ("当日已实现", f"{_pnl(realized)}{_pct(realized, colored=True)}"),
    ]
    metric_fields = [
        {"text": {"tag": "lark_md", "content": f"**{k}**\n{v}"}, "is_short": True}
        for k, v in metrics
    ]
    ticker_map = ticker_map or {}
    leverage_map = leverage_map or {}
    pos_fields = []
    for pos in pos_rows:
        sym = str(pos.get("symbol") or "")
        raw_amt = float(pos.get("positionAmt") or pos.get("position_amt") or 0)
        side_cn = "多" if raw_amt > 0 else "空"
        lev_raw = pos.get("leverage")
        if lev_raw in (None, "", "?"):
            lev_raw = leverage_map.get(sym)
        try:
            lev = f"{float(lev_raw):g}" if lev_raw not in (None, "", "?") else "?"
        except (TypeError, ValueError):
            lev = str(lev_raw) if lev_raw else "?"
        try:
            lev_f = float(lev_raw) if lev_raw not in (None, "", "?") else 0.0
        except (TypeError, ValueError):
            lev_f = 0.0
        if not lev_f:
            lev_f = _pos_leverage(pos, sym, leverage_map) or 1.0
        amt = abs(raw_amt)
        mark = float(pos.get("markPrice") or pos.get("mark_price") or 0)
        entry = float(pos.get("entryPrice") or pos.get("entry_price") or 0)
        upnl = float(pos.get("unRealizedProfit") or pos.get("unrealizedProfit") or 0)
        # 市值 = 名义价值 (之前误写成 notional+unreal, 导致总数≠分项之和)
        notional = _pos_notional(pos, amt, mark)
        # 保证金 = 实际占用 (逐仓用 isolatedWallet, 全仓用 positionInitialMargin;
        # 之前用 isolatedMargin 会随浮盈亏浮动, 与 App 显示不一致)
        margin = _pos_margin(pos, notional, lev_f)
        if margin:
            pct = upnl / margin * 100 if margin else 0
        else:
            pct = (mark - entry) / entry * lev_f * 100 if entry else 0
            if raw_amt < 0:
                pct = -pct
        # 占比与顶部总计保持一致: 相对净值 (之前分项用余额、总数用净值)
        share = margin / net * 100 if net else 0.0
        chg = ticker_map.get(sym)
        if chg is not None:
            chg_color = "red" if chg >= 0 else "green"
            chg_str = f" · 24h <font color='{chg_color}'>{chg:+.1f}%</font>"
        else:
            chg_str = ""
        color = "red" if upnl >= 0 else "green"
        pos_fields.append(
            {
                "text": {
                    "tag": "lark_md",
                    "content": (
                        f"**{sym}@{side_cn} {lev}x**{chg_str}\n"
                        f"市值 {notional:.1f}U · 保证金 {margin:.1f}U · "
                        f"占比 {share:.1f}%\n"
                        f"<font color='{color}'>{upnl:+.2f}</font> USDT "
                        f"(<font color='{color}'>{pct:+.1f}%</font>)"
                    ),
                },
                "is_short": True,
            }
        )
    elements: list[dict[str, Any]] = [{"tag": "div", "fields": metric_fields}]
    if pos_rows:
        elements.extend(
            [
                {"tag": "hr"},
                {
                    "tag": "markdown",
                    "content": (
                        f"📈 **持仓 {len(pos_rows)} 个** · 未实现 {_pnl(unreal)}"
                    ),
                },
                {"tag": "div", "fields": pos_fields},
            ]
        )
    card: dict[str, Any] = {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": elements,
    }
    if orders:
        order_fields = []
        for order in orders[:10]:
            if not isinstance(order, dict):
                continue
            sym = str(order.get("symbol") or "")
            qty = (
                order.get("origQty")
                or order.get("orig_qty")
                or order.get("quantity")
                or 0
            )
            price = order.get("price") or order.get("stopPrice") or 0
            pos_side = str(
                order.get("positionSide") or order.get("position_side") or ""
            ).upper()
            if pos_side == "LONG":
                side_cn = "多"
            elif pos_side == "SHORT":
                side_cn = "空"
            else:
                side_cn = (
                    "多" if str(order.get("side") or "").upper() == "BUY" else "空"
                )
            o_lev = leverage_map.get(sym)
            try:
                o_lev_s = f"{float(o_lev):g}x" if o_lev is not None else "?x"
            except (TypeError, ValueError):
                o_lev_s = f"{o_lev}x" if o_lev else "?x"
            chg = ticker_map.get(sym)
            if chg is not None:
                chg_color = "red" if chg >= 0 else "green"
                chg_str = f" · 24h <font color='{chg_color}'>{chg:+.1f}%</font>"
            else:
                chg_str = ""
            order_fields.append(
                {
                    "text": {
                        "tag": "lark_md",
                        "content": (
                            f"**{sym}@{side_cn} {o_lev_s}**{chg_str}\n"
                            f"{float(qty):g} @ {float(price):g}"
                        ),
                    },
                    "is_short": True,
                }
            )
        card["elements"].append({"tag": "hr"})
        card["elements"].append(
            {"tag": "markdown", "content": f"📌 **挂单 {len(orders)} 个**"}
        )
        card["elements"].append({"tag": "div", "fields": order_fields})
    return card


async def push_overview(binance_client: Any, gateway: Any, target: str) -> bool:
    """Gather account state and push the overview card; False on failure."""
    try:
        (
            bal,
            positions,
            orders,
            now,
            realized,
            realized_yesterday,
            ticker_map,
            leverage_map,
        ) = await _gather(binance_client)
        card = _overview_card(
            bal,
            positions,
            orders,
            realized,
            title=f"📊 账户总览 {now.strftime('%m-%d %H:%M')}",
            realized_yesterday=realized_yesterday,
            ticker_map=ticker_map,
            leverage_map=leverage_map,
        )
        sent = await gateway.send_card(card, target)
        return bool(sent)
    except Exception:
        logger.exception("推送账户总览失败")
        return False
