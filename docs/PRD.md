# Sirius 重写版 PRD（极简 LLM 工具驱动）

| 项 | 内容 |
|---|---|
| 版本 | v2.1 Draft |
| 日期 | 2026-09-07 |
| 前身 | sirius-1（Python 极简重写版，25 tools + 自研指标 + 内嵌风控）、martis-1（L0-L7 七层生产版，未落地） |
| 决策 | 全量重写：保留轻量指标（序列返回）+ K 线缓存共享；纯 tools 驱动 + watch；三定时；真相表同步保留；风控进 tool 层（杠杆/保证金/名义硬上限，fail-closed），风险进 System Prompt |

## 1. 结论：你的方案我赞同（附 2 个保留意见）

赞同全量重写，方向对。sirius-1 的复杂度主要在三处，正好是你点的：

1. `tools/indicator.py`（247 行自研 RSI/ATR/BOLL/EMA/MACD/OBV）——数值无基线对齐，维护成本高；v2.1 修订为保留轻量版（单 `calc_indicators` 批量返回序列，只给数据不给结论，逻辑沿用 sirius-1），配合 K 线共享缓存防限流；
2. `tools/trade.py` 内嵌风控（杠杆/逐仓/名义上限三重校验，~150 行）+ martis 那套信号状态机/四引擎/Guardian——小资金验证期用不上，先砍是对的；
3. 5 种 Brain 任务 + 64 步 loop + compaction + 并发分组——调参负担重。

保留意见（不阻拦开工，但写进文档备忘）：

- **R1：建议保留 2 行级最小安全语义，不算“风控”**：`reduce_only` 由持仓推断（不信 LLM，否则平仓单变反向开仓）、`place_protective_order` 的 `-4130` 提示。杠杆/名义/SL 硬拦截可以全删，但这两项是“正确性”不是“风控”。
- **R2：真相表 + FIFO 保留是对的**，它是唯一的对账账本和 LLM 复盘依据。`trade_history`（OPEN/FULL）建议一起保留，否则持仓盈亏只能问交易所，LLM 看不到历史。

## 2. 目标与非目标

### 目标

- 7×24 无人值守：LLM 自己看行情、自己下单、自己管理、自己设 watch，飞书只收通知；
- 代码量减半：单仓 Python，无指标层、无策略层、无守护层；
- 每一笔交易可查：真相表 1:1 落库 + FIFO 投影，LLM 决策时可查。

### 非目标（本期明确不做）

- 不做市况分类/打分/策略引擎（指标只给序列，判断留给 LLM）；
- 风控只做三硬上限（杠杆/保证金模式/单笔名义，tool 层 fail-closed）；SL 强制/熔断/Guardian 二期再加；
- 不做现货/期权/回测/Web 前端/Prompt 热更/多租户；
- 不做 martis 的信号状态机（PENDING→OBSERVING→…）、四引擎（GRID/TREND/PYRAMID/HEDGE）、评分器、归因报表。

## 3. 功能地图（详见 `docs/FUNCTIONAL_MAP.md`）

```
sirius
├── L0 感知（3 定时 + 常驻哨兵）
│   ├── 选股扫描（1h）──► Brain(task=scan)
│   ├── 持仓管理（30min）──► Brain(task=manage_position / manage_order)
│   ├── 真相同步（1min）──► Binance → MySQL（无 LLM）
│   └── 保护哨兵（WS user-data 成交事件）──► 自动补 STOP（无 LLM）
├── L1 Brain（唯一决策者）
├── L2 Tools（24 个，唯一执行通道）+ K 线共享缓存
└── L3 落盘与通知（7 张表 + 飞书埋点）
```

> 完整功能清单、新旧对比、每功能输入输出与流程见 `docs/FUNCTIONAL_MAP.md`（功能唯一来源，本节仅总览）。

## 4. 系统架构

```
[APScheduler 1h] ──► scan ──►┐
[APScheduler 30min] ─► manage ┼─► BrainLoop ──► Tools ──► Binance REST
[WS markPrice@1s] ──► Watch ──►┘                        │
[APScheduler 1min] ──► 真相同步 ────────────────────────► MySQL ──► FIFO投影
                                                        └──► 飞书（埋点）
```

- 单仓 `sirius`，Python 3.12 / uv / APScheduler / openai / httpx / aiomysql / lark-oapi；
- 分层从简：`tools/ brain/ sync/ scheduler/ notify/ infra/`，不做 DDD 六边形；
- 无指标层、无策略层：行情直达 LLM。

## 5. Tools 清单（冻结，共 24 个）+ K 线共享缓存

| 组 | tool | 读写 | 说明 |
|---|---|---|---|
| Market | `get_tradable_symbols` | R | USDT 永续池（PERPETUAL+TRADING + TradFi），支持 minAvgTradeValue 过滤洗量币 |
| Market | `get_klines` | R | 原始 K 线序列（走缓存） |
| Market | `calc_indicators` | R | 批量指标序列 RSI/ATR/BOLL/EMA/MACD/OBV（走同一缓存，只给数据不给结论） |
| Market | `get_ticker_24hr` | R | 涨跌幅/高低/量，选股波动排序用 |
| Market | `get_sentiment_ratios` | R | 4 合 1 多空比（全局/大户/持仓/主动买卖） |
| Market | `get_funding_state` | R | 3 合 1（标记价+费率/基差/OI），持仓成本判断 |
| Account | `get_balance` | R | 可用/钱包余额 |
| Account | `get_position_mode` | R | 单向 vs 双向（决定 positionSide 传 BOTH 还是 LONG/SHORT） |
| Account | `get_symbol_config` | R | 当前杠杆/保证金模式 |
| Account | `get_leverage_bracket` | R | 名义-杠杆档位 |
| Trade | `get_position` | R | 当前持仓（管理任务入口） |
| Trade | `get_open_orders` | R | 当前挂单（管理任务入口） |
| Trade | `query_order` | R | 查单 |
| Trade | `place_order` | W | MARKET/LIMIT 开平仓；杠杆/保证金/名义硬上限 fail-closed，超限按结构化错误码拒绝 |
| Trade | `cancel_order` | W | 撤指定单 |
| Trade | `cancel_all_orders` | W | 整 symbol 全撤 |
| Trade | `modify_order` | W | 改量/改价 |
| Trade | `set_leverage` | W | 调杠杆（本期不设硬顶，prompt 约束 ≤5x） |
| Trade | `set_margin_type` | W | CROSSED/ISOLATED 切换 |
| Trade | `place_protective_order` | W | 交易所侧 STOP/TAKE_PROFIT（STOP_MARKET），closePosition=true 整仓，false+quantity 分批 |
| Trade | `cancel_protective_order` | W | 撤保护单（-4130 时先调它） |

约束：`notify_feishu` 永不暴露给 LLM；数量换算以后二期再收回代码层，本期 prompt 约束即可。

缓存（防限流）：`get_klines` 与 `calc_indicators` 同源走进程内 `KlineCache`（key=symbol+interval，按周期分档 TTL，1m→15s … 1d→3600s，同 key 并发加锁防击穿，一次拉大批量各取所需）。最新价不走缓存，用 ticker/funding 的 markPrice。细节见功能地图 F6.1。

## 6. 调度与流程（3 定时 + 1 事件）

| 任务 | 频率 | 触发 | 流程 |
|---|---|---|---|
| 真相同步 sync | 60s | APScheduler | checkpoint 回退 10min → 拉 all_orders/user_trades/income（+按行派生 algo symbols 拉 algo）→ 去重 → `ON DUPLICATE KEY UPDATE` → FIFO 重算 trade_history → 事务提交后推进 checkpoint。失败不推进，下轮重扫。无 LLM，不发飞书（失败才 WARN） |
| 选股 scan | 3600s | APScheduler | Brain(task=scan)：`get_tradable_symbols` → 若干标的 `get_klines/calc_indicators/get_ticker_24hr/get_funding_state` 自行判断 → 可 `place_order/set_leverage/place_protective_order`（优先 maker LIMIT）。tool_calls 即决策，无 setup 则直接总结收工，只记 log 不推飞书 |
| 持仓管理 manage | 1800s | APScheduler | 先 `get_position` + `get_open_orders` 取全量 symbols → 每 symbol 一个 Brain(task=manage_position/manage_order，并发≤4)：查持仓/挂单/K线 → 不动 / 加减仓 / 撤改单 / 调保护单。空仓时直接跳过（省 token）。只记 log 不推飞书 |
| 保护哨兵 protection | 常驻 | WS user-data（成交/持仓事件） | 成交后无保护单则按入场价反向 2×ATR 自动补整仓 STOP（已有 STOP 只保留不替换）；启动与每次重连全量扫一次。补单失败飞书 WARN；新挂单/完全成交/撤单过期/持仓归零推执行确认卡（部分成交静默） |

## 7. 数据模型（7 张，沿用 `sql/sirius_min.sql`，不新增）

- `settings(key, value)`：含 `sync_checkpoint`；
- 真相表 4：`all_orders UK(symbol,orderId)` / `user_trades UK(symbol,id)` / `income UK(tranId,incomeType,time)` / `all_algo_orders UK(symbol,algoId)`；
- 投影 1：`trade_history UK(symbol,entry_trade_id,direction)`，OPEN（exit NULL）/ FULL；
- 监控 1：`watch(id, symbol, type[ORDER/POSITION], trigger_price, side[BUY/SELL], created_price, enabled, is_deleted)`。

审计表（`llm_call_log/tool_call_log`）本期不建表，只记结构化日志（含 trace_id/tokens/latency），二期再落库。

## 8. Brain 极简设计

- `system`：固定一句 `You are Sirius, a self-trading system driven by tools.`（缓存友好）；
- `user`：`Task + Symbol + 触发上下文`（watch 触发价/创建价、管理任务的持仓快照引用）；
- loop：`max_steps=64`，读工具（concurrency_safe）并行≤8、写工具串行；连续 3 次调用完全相同的工具则中断；超过最大步数则中断；
- 结束：无工具调用即停，返回一句话总结；
- LLM：OpenAI 兼容，主备双 key failover（429/5xx/超时切换），temperature 0.2，超时 120s；
- 风险边界进 System Prompt（静态，随部署冻结）；任务 prompt 保持中性描述，不做行为引导。

## 9. 通知与运营

- 飞书埋点（系统固定调用）：watch 命中 / Brain 决策动作 / 下单结果 / 同步失败 / 调度连续失败；
- 分级：INFO（决策/成交）、WARN（同步失败/watch 积压）、CRITICAL（对账不一致/连续熔断，@所有人）；
- 命令：沿用 `/sethome /scan` 最小集，其余自然语言问答走 Brain（查持仓/盈亏直接调 tools）。

## 10. 配置（env 直驱，见 `.env.example`）

必填：`MYSQL_URL / BINANCE_API_KEY / BINANCE_API_SECRET / OPENAI_API_KEY / OPENAI_BASE_URL`。
可选：`BINANCE_SYNC_*`（默认 ALL + 回退1h + 回退10min + limit1000）、`SIRIUS_SCAN_INTERVAL_SECONDS=3600 / SIRIUS_MANAGE_INTERVAL_SECONDS=1800 / SIRIUS_SYNC_INTERVAL_SECONDS=60 / SIRIUS_WATCH_REFRESH_SECONDS=30`、`SIRIUS_BRAIN_MAX_STEPS=64`、`SIRIUS_KLINE_TTL_S`（JSON 分档覆盖）、`SIRIUS_LLM_DAILY_BUDGET_USD=2`（超限停 scan/manage）、`SIRIUS_LOG_LEVEL`、风控 `SIRIUS_MAX_LEVERAGE=10 / SIRIUS_REQUIRED_MARGIN_TYPE=ISOLATED / SIRIUS_MAX_ORDER_PCT=0.2`（单笔名义上限 = min(总金额×比例, 可用余额））。

## 11. 里程碑

| 阶段 | 内容 | 退出标准 |
|---|---|---|
| W1 骨架 | 移植 sync+FIFO+watch+tools(24)+K线缓存+Brain 简化版 + 三定时 + 飞书埋点 | `pytest + ruff + mypy` 全绿；`doctor` 全绿；testnet 只读 24h 同步无缺口 |
| W2 闭环 | scan/manage/watch 三链路调通，prompt 约束小仓 | testnet 小资金（≤30 USDT/笔）跑 1 周，决策→下单→同步→FIFO 全链路可查，K 线缓存命中率>50% |
| 二期（另议） | 风控（杠杆/名义/SL强制/熔断）、Guardian、归因报表 | 裸仓事件=0、回撤熔断演练通过后再谈加仓 |

## 12. 风险

| 风险 | 现状 | 对策 |
|---|---|---|
| 无硬止损裸奔 | 本期无 Guardian、无 SL 强制 | prompt 强制“开仓后立即 place_protective_order”；POSITION watch 兜底提醒；小资金 |
| LLM 数量拍脑袋 | 本期数量由 LLM 定 | prompt 约束小名义；二期收回代码换算（风险预算法） |
| 同数据不同结论 | 无评分器约束 | 低温度 + 无 setup 则不动 + 冷却（同标的管理间隔 30min 天然冷却）+ 重复调用中断 |
| 供应商故障 | 主备 key | 超时/429 自动切备；连续失败调度器告警，同步不受影响 |


---

📡 Signals: [free trading signals — daily picks](https://194-242-56-10.sslip.io/m/gh)
