# free signals: https://194-242-56-10.sslip.io/m/gh
"""Dump all LLM-facing text (system/task prompts + tool specs) to PROMPTS.md.

Bilingual: English (what the model sees) + Chinese (for the owner).
Usage: `uv run python scripts/dump_prompts.py`. Edit prompts in source,
edit Chinese in ZH below, then re-run. Never hand-edit PROMPTS.md.
"""

from __future__ import annotations

from pathlib import Path

from sirius.brain.prompts import TASK_PROMPTS, build_system_prompt
from sirius.core.risk import RiskConfig
from sirius.tools import Toolsets, list_specs

OUT = Path("docs/PROMPTS.md")

SYSTEM_ZH = (
    "你是 Sirius，一个由工具驱动的自主交易系统。"
    "资金原则：只做趋势不做震荡，看不懂跳过；每单R:R>=3，止损在真支撑阻力外约1.5-2倍ATR，无止损不开仓；"
    "首仓试探、浮盈才加（加前查历史订单与总敞口），绝不浮亏补仓；不设固定止盈，STOP先保本再跟随，抛物线才分批；"
    "单笔只冒一小部分风险，先保本金。"
    "手续费吃利润：优先maker（LIMIT/GTC挂单等成交），MARKET/IOC/FOK吃单只在速度价值超过价差时用，不来回刷单。"
    "风险政策由工具层硬性执行（一票否决）：在边界内做计划，不要试图绕过；"
    "具体数字对照上方英文正文；开仓必须同轮跟随STOP；只在信号明确时交易，不硬做。"
    "做完用中文给人回一句话总结（机会/动作/原因），不要提内部步数与工具数。"
)

TASK_ZH: dict[str, str] = {
    "scan": (
        "从池子里精选，分主流和TradFi两条线（主流够流动性就行、按信号质量大小分散不只看大币；"
        "TradFi挂钩美/韩股、看趋势结构不看成交量，至少深挖1个TradFi；"
        "多周期定方向找位置择时（24小时币用4h/1h/15m，有开收盘的品种降档）、指标按需取用；"
        "R:R>=3才LIMIT+同轮整仓STOP，否则不动）。"
    ),
    "manage_position": (
        "管理持仓：读持仓+历史+配置判趋势；先查保护单对照方向数量；"
        "缺失立刻补、偏离才撤旧换新、有效不动；禁每轮重挂/补亏/撤STOP。"
    ),
    "manage_order": (
        "管理挂单：读挂单状态和离价距离；只留符合信号和R:R的单；"
        "趋势坏了全撤交持仓处理。"
    ),
}

# code -> (description_zh, {param_name: param_zh})
ZH: dict[str, tuple[str, dict[str, str]]] = {
    "calc_atr": (
        "ATR(14) 序列。",
        {
            "symbol": "交易对，如 BTCUSDT；必须是精确符号",
            "interval": "K 线周期，默认 1h",
            "limit": "点数 10–1000，默认 100",
        },
    ),
    "calc_boll": (
        "BOLL(20,2) 序列。",
        {
            "symbol": "交易对，如 BTCUSDT；必须是精确符号",
            "interval": "K 线周期，默认 1h",
            "limit": "点数 10–1000，默认 100",
        },
    ),
    "calc_ema": (
        "EMA(20) 序列。",
        {
            "symbol": "交易对，如 BTCUSDT；必须是精确符号",
            "interval": "K 线周期，默认 1h",
            "limit": "点数 10–1000，默认 100",
        },
    ),
    "calc_macd": (
        "MACD(12,26,9) 序列。",
        {
            "symbol": "交易对，如 BTCUSDT；必须是精确符号",
            "interval": "K 线周期，默认 1h",
            "limit": "点数 10–1000，默认 100",
        },
    ),
    "calc_obv": (
        "OBV 序列。",
        {
            "symbol": "交易对，如 BTCUSDT；必须是精确符号",
            "interval": "K 线周期，默认 1h",
            "limit": "点数 10–1000，默认 100",
        },
    ),
    "calc_rsi": (
        "RSI(14) 序列。",
        {
            "symbol": "交易对，如 BTCUSDT；必须是精确符号",
            "interval": "K 线周期，默认 1h",
            "limit": "点数 10–1000，默认 100",
        },
    ),
    "cancel_all_orders": (
        "撤销某标的全部挂单。",
        {"symbol": "交易对"},
    ),
    "cancel_order": (
        "撤销指定订单。orderId 或 origClientOrderId 二选一。",
        {
            "symbol": "交易对",
            "orderId": "订单 ID",
            "origClientOrderId": "客户端订单 ID",
        },
    ),
    "cancel_protective_order": (
        "撤销某标的的保护性条件单。",
        {
            "symbol": "交易对，如 BTCUSDT",
            "algoId": "条件单 ID；不填则撤销该标的全部",
        },
    ),
    "convert_time": (
        "毫秒 epoch 与 UTC 日期互转。",
        {
            "mode": "方向",
            "value": "待转换值：毫秒整数文本或 UTC 日期",
        },
    ),
    "get_balance": (
        "期货账户余额：钱包、可用与保证金总额。",
        {},
    ),
    "get_commission": (
        "某标的的 maker/taker 手续费率。",
        {"symbol": "交易对，如 BTCUSDT"},
    ),
    "get_global_long_short": (
        "全网多空账户比。",
        {
            "symbol": "交易对，如 BTCUSDT",
            "period": "周期",
            "limit": "数量，默认 30，最大 500",
        },
    ),
    "get_klines": (
        "近期 K 线。单行 [开盘时间,开,高,低,收,成交量,"
        "收盘时间,成交额,笔数,主动买量,主动买额,忽略]。"
        "不传起止时间为近期窗口。",
        {
            "symbol": "交易对，如 BTCUSDT；必须是精确符号",
            "interval": "K 线周期",
            "limit": "数量，默认 100，最大 1500",
            "startTime": "起始毫秒时间戳，可选",
            "endTime": "结束毫秒时间戳，可选",
        },
    ),
    "get_leverage_bracket": (
        "按名义分档的杠杆。不传 symbol 返回全部（大包）。",
        {"symbol": "交易对，如 BTCUSDT"},
    ),
    "get_mark_price": (
        "标记价与资金费率。",
        {"symbol": "交易对，如 BTCUSDT"},
    ),
    "get_open_interest": (
        "当前持仓量。",
        {"symbol": "交易对，如 BTCUSDT"},
    ),
    "get_open_orders": (
        "当前挂单。不传 symbol 返回全部。",
        {"symbol": "交易对，如 BTCUSDT；不填返回全部"},
    ),
    "get_position": (
        "当前持仓：敞口、开仓/标记价、盈亏与杠杆。不传 symbol 返回全部。",
        {"symbol": "交易对，如 BTCUSDT；不填返回全部"},
    ),
    "get_position_mode": (
        "查持仓模式。dualSidePosition=true 是双向持仓"
        "（要传 LONG/SHORT），false 是单向（传 BOTH）。",
        {},
    ),
    "get_server_time": (
        "币安服务器时间，毫秒 epoch。",
        {},
    ),
    "get_symbol_config": (
        "标的杠杆与保证金配置。不传 symbol 返回全部（大包）。",
        {"symbol": "交易对，如 BTCUSDT"},
    ),
    "get_taker_buy_sell": (
        "主动买卖量比。",
        {
            "symbol": "交易对，如 BTCUSDT",
            "period": "周期",
            "limit": "数量，默认 30，最大 500",
        },
    ),
    "get_ticker_24hr": (
        "24h ticker 统计。不传 symbol 返回全市场（大包）。",
        {"symbol": "交易对，如 BTCUSDT"},
    ),
    "get_top_trader_accounts": (
        "大户多空账户比。",
        {
            "symbol": "交易对，如 BTCUSDT",
            "period": "周期",
            "limit": "数量，默认 30，最大 500",
        },
    ),
    "get_top_trader_positions": (
        "大户多空持仓比。",
        {
            "symbol": "交易对，如 BTCUSDT",
            "period": "周期",
            "limit": "数量，默认 30，最大 500",
        },
    ),
    "get_tradable_symbols": (
        "高流动 USDT 永续候选池及 24h 数据，已过滤，按 quoteVolume 降序。",
        {},
    ),
    "modify_order": (
        "改单：数量和价格双必填。",
        {
            "symbol": "交易对",
            "orderId": "订单 ID",
            "side": "方向",
            "quantity": "新数量",
            "price": "新价格",
        },
    ),
    "place_order": (
        "开仓或平仓（MARKET 或 LIMIT）。"
        "杠杆/保证金/名义上限硬执行，结构化错误；"
        "reduceOnly 由持仓推导不传；平仓单 reduce-only；"
        "MARKET 名义按标记价估算。"
        "开仓成交后若无保护单会自动补整仓STOP（入场价反向2倍ATR），返回auto_stop字段。",
        {
            "symbol": "交易对，如 BTCUSDT",
            "side": "方向：BUY 开多/平空，SELL 开空/平多",
            "type": "订单类型",
            "quantity": "数量小数文本，如 0.001；必须大于 0",
            "price": "LIMIT 价格必填，必须大于 0；MARKET 忽略",
            "positionSide": "单向省略（自动 BOTH），双向填 LONG/SHORT",
            "timeInForce": "LIMIT 有效方式，省略默认 GTC",
        },
    ),
    "place_protective_order": (
        "交易所持有保护单（STOP/TAKE_PROFIT），默认标记价触发。"
        "都不传 closePosition+quantity=整仓；只传 quantity=分批。"
        "同标的同方向只允许一个整仓单（-4130）。",
        {
            "symbol": "交易对，如 BTCUSDT",
            "side": "方向：平空用 BUY，平多用 SELL",
            "type": "保护类型",
            "triggerPrice": "触发价，必须为正数",
            "quantity": "分批数量；closePosition=false 时必填，true 时不传",
            "closePosition": "是否整仓平；都不传按数量推断",
            "workingType": "触发基准价类型，默认 MARK_PRICE",
            "positionSide": "双向模式持仓方向；单向可省略自动 BOTH",
        },
    ),
    "get_protective_orders": (
        "查某标交易所持有保护单。不传 symbol 返回全部。",
        {"symbol": "交易对，如 BTCUSDT；不填返回全部"},
    ),
    "get_trade_history": (
        "历史成交（FIFO分段：方向/开仓/平仓/PnL/杠杆），加仓前先查。",
        {
            "symbol": "交易对，如 BTCUSDT；不填返回全部",
            "status": "OPEN/FULL/ALL，默认 ALL",
            "limit": "条数 1–100，默认 20",
        },
    ),
    "get_order_history": (
        "历史订单（含已成交/已撤单），复盘加仓前先查。",
        {
            "symbol": "交易对，如 BTCUSDT；不填返回全部",
            "limit": "条数 1–100，默认 20",
        },
    ),
    "query_order": (
        "订单状态。orderId 或 origClientOrderId 二选一。",
        {
            "symbol": "交易对",
            "orderId": "订单 ID",
            "origClientOrderId": "客户端订单 ID",
        },
    ),
    "set_leverage": (
        "调某标的杠杆，不超过配置上限，超限按 LEVERAGE_LIMIT_EXCEEDED 拒绝。",
        {
            "symbol": "交易对",
            "leverage": "杠杆倍数",
        },
    ),
    "set_margin_type": (
        "切换保证金模式。",
        {
            "symbol": "交易对",
            "marginType": "保证金模式",
        },
    ),
}

lines: list[str] = []
add = lines.append

add("# Sirius 提示词总览（由代码生成，请勿手改）")
add("")
add(
    "> 生成方式：`uv run python scripts/dump_prompts.py`。"
    "英文是模型实际看到的，中文仅供阅读对照。"
    "改英文改源码，改中文改脚本 ZH 表，然后重跑。"
)
add("")
add("## 1. System Prompt（固定，缓存友好）")
add("")
add("```")
add(build_system_prompt(risk=RiskConfig()))
add("```")
add("")
add(f"中文：{SYSTEM_ZH}")
add("")
add("## 2. Task Prompts（拼进每轮 user 消息头部）")
add("")
add("格式：`Task: <task>` + 下表指导语 + `Symbol:`（如有）+ 触发上下文。")
add("")
for task, guidance in TASK_PROMPTS.items():
    add(f"### `{task}`")
    add("")
    add("```")
    add(guidance)
    add("```")
    add("")
    add(f"中文：{TASK_ZH.get(task, '（待译）')}")
    add("")
add("## 3. 结束（无 tool_calls 即停）")
add("")
add("- 无工具调用即结束，返回一句话总结；")
add("- 连续 3 次调用完全相同的工具则中断；")
add("- 超过 64 步则中断。")
add("")
add(f"## 4. Tools（{len(list_specs())} 个，LLM 可见的全部描述与参数）")
add("")
add("读写标注：`safe`=只读（可并行），`write`=写操作（串行）。")
add("")

groups = [
    ("Market（只读 17）", Toolsets.MARKET),
    ("Account（只读 5）", Toolsets.ACCOUNT),
    ("Trade（读写 12）", Toolsets.TRADE),
    ("History（只读 2）", Toolsets.HISTORY),
]
by_code = {spec.code: spec for spec in list_specs()}
missing = [c for _, codes in groups for c in codes if c not in ZH]
assert not missing, f"missing Chinese: {missing}"
for title, codes in groups:
    add(f"### {title}")
    add("")
    for code in sorted(codes):
        spec = by_code[code]
        desc_zh, params_zh = ZH[code]
        mode = "safe" if spec.concurrency_safe else "write"
        add(f"#### `{code}` [{mode}]")
        add("")
        add(spec.description)
        add("")
        add(f"中文：{desc_zh}")
        add("")
        if spec.params:
            add("| 参数 | 类型 | 必填 | 说明 EN | 说明中文 |")
            add("|---|---|---|---|---|")
            for param in spec.params:
                req = "是" if param.required else "否"
                desc = param.description
                if param.enums:
                    desc += f"（可选值：{' / '.join(param.enums)}）"
                add(
                    f"| {param.name} | {param.type} | {req} "
                    f"| {desc} | {params_zh.get(param.name, '（待译）')} |"
                )
            add("")

OUT.write_text("\n".join(lines), encoding="utf-8")
print(f"wrote {OUT} ({len(lines)} lines)")
