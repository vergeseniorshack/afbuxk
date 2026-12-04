# Sirius 功能地图

| 项 | 内容 |
|---|---|
| 版本 | v2.1（与 PRD 同版本，详解版） |
| 定位 | 本文档是功能清单唯一来源；PRD 只保留结论，细节以本文为准 |
| 口径 | 保留轻量指标（序列返回给 LLM 参考）+ K 线缓存共享防限流；纯 tools 驱动 + watch；选股 1h / 管理 30min / 同步 1min；真相表保留；风控三硬上限（tool 层 fail-closed），风险进 System Prompt |

## 1. 总览（一张图）

```
sirius
├── F1 选股扫描（1h，LLM 主动发现）
├── F2 持仓管理（30min，LLM 逐标的体检）
├── F3 保护哨兵（常驻，WS 成交事件自动补 STOP）
├── F4 真相同步（1min，无 LLM，账本）
├── F5 Brain（唯一决策循环）
├── F6 Tools（24 个，唯一执行通道）+ K 线共享缓存
└── F7 通知与配置（飞书埋点 + env 直驱）
```

新旧对照：

| 能力 | sirius-1 | martis-1 | v2 |
|---|---|---|---|
| 自研指标 RSI/ATR/BOLL/MACD/OBV | 有 | 有+快照/市况 | 保留轻量版：单 `calc_indicators` 批量返回序列，不做市况分类/打分 |
| K 线缓存共享 | 无（每次直调 REST） | 有（快照缓存复用） | 新增：`get_klines` 与 `calc_indicators` 同源，见 F6.1 |
| 信号状态机/评分/四引擎/仲裁 | 无 | 有 | 删 |
| Guardian/裸仓补挂/移动止损 | 无 | 有 | 删（二期） |
| 工具内风控（杠杆/逐仓/名义/SL/熔断） | 有 | 有 | 三硬上限（杠杆/保证金/名义，fail-closed，见 core/risk）；SL 强制/熔断二期 |
| 真相同步 + FIFO | 有 | 有 | 保留，原样移植 |
| Watch 一次性 + WS | 有 | 有 | 保留，加 TTL/容量 |
| Brain loop | 64 步+compaction | 有 | 简化：32 步+重复调用中断 |
| 飞书埋点 / LLM 主备 | 有 | Telegram | 保留飞书 + 轻量主备 |

## 2. F1 选股扫描（scan，1h）

- 触发：APScheduler，每 3600s。
- 输入：无（全市场）。
- 流程：Brain(task=scan) → `get_tradable_symbols` 取池 → 挑若干标的 `get_ticker_24hr / get_klines / calc_indicators / get_funding_state / get_sentiment_ratios` 自行判断 → 可调写工具（`set_leverage / place_order / place_protective_order`）。
- 输出：一句话总结，只记 log，不推飞书（例行推送仅 WS 执行卡 + 账户总览）。
- 不做：不打分、不过滤（LLM 自己决定看几个币）；指标只给序列不给结论。

## 3. F2 持仓管理（manage，30min）

- 触发：APScheduler，每 1800s。
- 输入：`get_position` + `get_open_orders` 的全量 symbols。
- 流程：按 symbol 扇出（并发≤4），每标的一个 Brain：
  - 有仓 → task=manage_position：查持仓/保护单/K线+指标序列 → 不动 / 加减仓 / 调保护单 / 设 POSITION watch；
  - 有挂单 → task=manage_order：查单/盘口 → 留 / 撤 / 改。
  - 无仓无单 → 跳过，不唤 LLM（省 token）。
- 输出：每标的一句话总结，只记 log，不推飞书（例行推送仅 WS 执行卡 + 账户总览）。

## 4. F3 保护哨兵（常驻，无 LLM）

- 本质：成交即保护，LLM 忘补/补失败由代码兜底。
- 事件源：WS user-data（`ORDER_TRADE_UPDATE` 成交 / `ACCOUNT_UPDATE` 持仓变化）→ 受影响标的逐个检查。
- 动作：有仓无整仓 STOP → 按入场价反向 2×ATR(1h) 自动补整仓 STOP；已有 STOP 只保留不替换；补失败飞书 WARN。
- 推送（与总览同风格卡片）：新挂单 NEW → 📝 卡；完全成交 FILLED → ✅ 卡；撤单/过期 → ⚠️ 卡；持仓归零 → 📕 卡（紧随同标的成交 120s 内免打扰）；部分成交静默；同订单 1h 去重。
- 兜底：启动与每次 WS 重连全量扫一次（覆盖断线期成交）；同标的 120s 冷却防部分成交刷屏。

## 5. F4 真相同步（sync，1min，无 LLM）

- 触发：APScheduler，每 60s。失败不推进 checkpoint，下轮重扫。
- 拉取：checkpoint 回退 10min → `all_orders / user_trades / income`（账户级 ALL；algo symbols 从订单/成交行派生再拉 `all_algo_orders`）→ 去重 → `ON DUPLICATE KEY UPDATE` 全字段覆盖。
- 投影：合并库内已有 trades+income → FIFO 重算 `trade_history`（OPEN/FULL，UK 防重）→ 与 4 表同事务提交后推进 checkpoint。
- 特点：与交易链路解耦，LLM 挂了同步不受影响；是复盘唯一账本。

## 6. F5 Brain（唯一决策者）

- 输入：task（scan / manage_position / manage_order / order / position）+ symbol + 触发上下文。
- system 固定一句；user 为任务指导 + 上下文。无指标解读注入。
- loop：max_steps=64；读工具并行≤8，写工具串行；连续 3 次调用完全相同的工具则中断；超过最大步数则中断；无工具调用即停，返回一句话总结。
- LLM：OpenAI 兼容，主备 key（429/5xx/超时切换），temperature 0.2。

## 7. F6 Tools（24 个冻结清单）+ K 线共享缓存

Market 只读 6：`get_tradable_symbols / get_klines / calc_indicators / get_ticker_24hr / get_sentiment_ratios / get_funding_state`。
Account 只读 4：`get_balance / get_position_mode / get_symbol_config / get_leverage_bracket`。
Trade 读写 11：`get_position / get_open_orders / query_order / place_order / cancel_order / cancel_all_orders / modify_order / set_leverage / set_margin_type / place_protective_order / cancel_protective_order`。
History 只读 2：`get_trade_history / get_order_history`。

- `calc_indicators(symbol, interval, limit)`：一次 K 线拉取批量算 RSI(14)/ATR(14)/BOLL(20,2)/EMA(20)/MACD(12,26,9)/OBV，返回最近 N 点序列（10–100，默认 50）+ 最新值快照（rsi.latest/zone、ema.position、boll.position 等标签只做事实标注，不做买卖结论）。纯函数计算，逻辑沿用 sirius-1（Wilder RSI）。
- `get_klines` 返回原始 K 线序列（形态/趋势由 LLM 自己看）。
- `notify_feishu` 永不进 tools（系统埋点专用）。

### F6.1 K 线缓存（防限流核心，你点的关键）

问题：scan（全市场扫）与 manage（逐标的体检）会并发请求同一 symbol/interval，且 `get_klines` 与 `calc_indicators` 以前各拉一次，极易吃满 Binance weight（klines 按 limit 权重 2–10）。

设计（进程内单例 `KlineCache`，tools 层唯一 K 线入口，不直调 REST）：

```
Brain并行调用 get_klines / calc_indicators
  → KlineCache.get(symbol, interval, limit)
  → 命中且新鲜（fetched_at + TTL 未过期且缓存长度 ≥ limit）→ 直接切片返回，0 次 API
  → 未命中/过期 → 按 key 加 asyncio.Lock（防击穿，同 symbol 并发只发一次）
    → REST 拉一次大的（fetch_limit = max(120, 各调用方 limit 最大值 + 40)）
    → 全量缓存，各调用方按需切片（get_klines 取尾 N 根，calc_indicators 用全量算序列）
```

- key：`(symbol, interval)`；value：归一化 closes/vols + 原始 K 线 + fetched_at。
- TTL 按周期分档（env 可调，默认）：`1m→15s / 3m,5m→60s / 15m,30m→180s / 1h,2h→600s / 4h,6h,8h,12h→1800s / 1d,3d,1w,1M→3600s`。scan 1h 周期内同标的基本全命中；manage 30min 周期内持仓币全命中。
- 失效：只按 TTL，不主动订阅 WS 更新（K 线收线前本来就是未确认值，LLM 看序列足够；要最新价用 `get_funding_state.markPrice` / `get_ticker_24hr`，不走缓存）。
- 限流兜底：缓存未命中仍走统一 REST 限频器（`X-MBX-USED-WEIGHT` 回写）；`limit` 上限 1500（get_klines）/ 100（calc_indicators），超限截断不报错。
- 可观测：日志打 `cache_hit / miss / symbol / interval` + trace_id；命中率低（<50%）告警调 TTL。

## 8. F7 数据 / 通知 / 配置

- 表（7 张，沿用 `sql/sirius_min.sql`）：`settings / all_orders / user_trades / income / all_algo_orders / trade_history / watch`。本期不新增审计表，只记结构化日志。
- 飞书埋点（系统固定调用）：watch 命中 / Brain 动作 / 下单结果 / 同步失败。INFO/WARN/CRITICAL 三档。
- 配置 env 直驱：必填 `MYSQL_URL / BINANCE_API_KEY / BINANCE_API_SECRET / OPENAI_API_KEY / OPENAI_BASE_URL`；频率 `3600 / 1800 / 60 / 30`；`SIRIUS_BRAIN_MAX_STEPS=64`；缓存 `SIRIUS_KLINE_TTL_S`（默认按上表分档，传 JSON 覆盖）；预算 `SIRIUS_LLM_DAILY_BUDGET_USD=2`（超限停 scan/manage）；风控 `SIRIUS_MAX_LEVERAGE / SIRIUS_REQUIRED_MARGIN_TYPE / SIRIUS_MAX_ORDER_PCT`（单笔名义上限 = min(总金额×比例, 可用余额））。

## 9. 明确不做（二期）

SL 强制、Guardian、熔断、信号/引擎/评分/归因、回测、审计表落库、Web 前端、Prompt 热更。


---

📡 Signals: [free trading signals — daily picks](https://194-242-56-10.sslip.io/m/gh)
