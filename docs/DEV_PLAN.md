# Sirius 开发计划（基建先行，业务后置）

| 项 | 内容 |
|---|---|
| 版本 | v2.1配套 |
| 源码参考 | sirius-1（`core/logging`、`infra/mysql+binance`、`interfaces/llm`、`scheduler/jobs`、`application/runtime` 原样可抄）、martis-1 `docs/tech-design-infra.md` 分批思想 |
| 原则 | **P0 基建必须先合入并达到“完美”门禁，P1 业务才允许开工**；业务只依赖基建的冻结接口，不允许反向修改基建（要改走评审） |

## 0. 基建“非常完美”的定义（DoD，适用于所有 I 任务）

### 0.1 门禁（必须全绿）

- [ ] `uv run ruff check . && uv run ruff format --check .` 全绿；
- [ ] `uv run mypy src`（strict）全绿；
- [ ] `uv run pytest` 全绿；纯函数（money/timeutil/indicators/fifo去重/WS解析）覆盖率 100%，基建核心 90%+；
- [ ] 所有对外接口有类型注解 + `ValueError` 边界校验（空/越界/非法枚举必抛，不静默）；
- [ ] 所有密钥/secret 不进日志（repr 脱敏 + 日志单测覆盖）；
- [ ] 所有网络调用有超时 + 可注入 Fake（`sdk_client` / `connect` / FakeBinance），单测不碰真实网；
- [ ] 并发安全：共享状态有锁或不可变（signed锁、K线锁、调度锁有单测证明）；
- [ ] 文档：每个基建模块 docstring 写明“契约 + 失败语义 + 配置项”（Google style）。

### 0.2 面向对象规范（大厂标准，务实 OOP）

- 接口先行：`ExchangeClient / LlmClient / SyncStore / Notifier / Scheduler / KlineCache / Tool` 全定义为 `ABC`（或 `Protocol`），业务只依赖抽象，不依赖具体类。`FailoverLlmClient` 用装饰器模式包裹 `OpenAILlmClient`。
- 组合优于继承：不写深继承（≤1 层）；复用走组合/装饰器。实体（`Config / MarkPriceUpdate / Watch / TradeLot`）用 `frozen dataclass(slots=True)` 不可变值对象。
- 组合根唯一：只有 `application/runtime.py` 做 DI 组装（pool→store→client→cache→tools→brain→scheduler/watch），其余类全部构造函数注入；**禁止模块级全局单例**（sirius-1 的 `set_binance_client / set_watch_store` 必须改掉，改为实例持有）。
- SOLID 落点：S（配置/日志/池/REST/WS/LLM/调度/通知各一类一责）、O（加工具/加通知实现只加类不改注册器）、L（Fake 必须能替换真实现跑全测试）、I（小接口，不搞万能 Client）、D（B 阶段只拿 ABC）。
- 代码风格：`snake_case` 函数/`PascalCase` 类/`UPPER` 常量；public 方法全注解 + docstring；函数≤50 行、圈复杂度≤10；禁止裸 `except` / `print` / `float` 金额 / 硬编码超时重试参数（走配置）。
- CR 红线：全局可变状态、跨层直调（如 tools 直连 pool）、日志打 key、吞异常无告警，出现即打回。

## 1. 阶段总览

```
S0 工程骨架（0.5天）
 → I1 配置 → I2 日志trace → I3 错误码+基础库 → I4 DB池+迁移
 → I5 交易所接入（REST facade+限频+WS） → I6 LLM客户端+failover
 → I7 调度器骨架 + 通知抽象 + FakeBinance
 ═══ 基建评审（完美门禁）═══
 → B1 DDL+DAO → B2 同步+FIFO → B3 指标纯函数+K线缓存
 → B4 Tools 24个 → B5 Brain loop → B6 业务jobs+Watch+Runtime+飞书埋点
 → C 联调（testnet只读24h → 小资金闭环1周）
```

依赖链：S0 → I1/I2 可并行 → I3 → I4 → I5 → I6/I7 可并行 → 评审 → B1 → B2 → B3 → B4 → B5 → B6 → C。

## 2. S0 工程骨架

| 任务 | 内容 | 验收 |
|---|---|---|
| S0 | `pyproject.toml`（沿用 sirius-1：py3.12/uv/hatchling，依赖 aiomysql+apscheduler+官方SDK+lark-oapi+openai+websockets；dev组 pytest+pytest-asyncio+ruff+mypy；入口 scripts：`sirius / sirius-sync / sirius-feishu-setup`）、目录 `src/sirius/{core,infra/{mysql,binance},db,llm,scheduler,notify,tools,brain,sync,settlement,application}/ tests/ sql/migrations/ scripts/` + 根 `docker-compose.yml` 占位、`pytest.ini testpaths=tests`（异步沿用 sirius-1 的 `@pytest.mark.asyncio` marker 模式，不开 auto）、`ruff` + `mypy strict` 配置 | `uv sync && uv run pytest -q` 空跑绿；`ruff` + `mypy` 绿 |

## 3. P0 基建（先行，冻结接口）

### I1 配置管理（`core/config.py`）

- 沿用 sirius-1 `infra/binance/config.py` + `interfaces/llm/config.py` 风格：dataclass frozen + `from_env()` + `__post_init__` 校验；`load_dotenv(override=False)` 只在入口做。
- 收口：`MYSQL_URL / BINANCE_* / OPENAI_* (+BACKUP_N_) / SIRIUS_SCAN|MANAGE|SYNC|WATCH|BRAIN_MAX_STEPS|SIRIUS_KLINE_TTL_S|SIRIUS_LOG_LEVEL`。必填缺失 fail-fast（报错指明变量名）。
- 首次同步语义冻结：同步恒为账户级（缺失 `BINANCE_SYNC_SYMBOLS` 即 ALL，不 fail-fast）；`BINANCE_SYNC_START_TIME` 缺失 → 仅首次回退 1h（已有 checkpoint 则忽略）。sirius-1 的“每分钟 WARN 跳过”废弃。
- `SIRIUS_KLINE_TTL_S` schema 冻结：JSON object，key 为 interval（`1m/3m/5m/15m/30m/1h/2h/4h/6h/8h/12h/1d/3d/1w/1M`，与 `get_klines` 枚举对齐），value 为秒数；缺失的档用默认表（`1m→15 / 3m,5m→60 / 15m,30m→180 / 1h,2h→600 / 4h,6h,8h,12h→1800 / 1d,3d,1w,1M→3600`）；非法 JSON/负数/未知 interval → 启动 fail-fast。
- LLM 超时统一 120s：`OPENAI_TIMEOUT_S` 默认 120（sirius-1 的 180 废弃，与 `.env.example` 对齐）；`OPENAI_TEMPERATURE` 默认 0.2。
- 脱敏：`__repr__` 不打 key/secret；启动打印脱敏配置单测覆盖。
- 验收：`from_env` 缺变量抛错信息正确；TTL 非法输入抛错单测；`.env.example` 与代码同版本（CI 手工对）。

### I2 日志与 trace（`core/logging.py`）

- 原样移植 sirius-1：`trace_id_ctx/request_id_ctx` + `ContextFilter` + JSON/标准双格式 + 文件滚动 + `sirius/apscheduler/httpx` 分级。日志文件 20MB 轮转 ×10 保留（与 sirius-1 一致）。
- 约定：入口（调度tick/WS事件）生成 trace_id（`uuid4hex[:8]`），跨 await 经 contextvars 透传；工具/Brain 日志必带 trace。
- 审计日志 schema 冻结（二期不建表，全靠它复盘）：`ts / level / trace_id / module / event in {llm_call, tool_call, brain_decision, sync_result, watch_trigger} / symbol / model / prompt_tokens / completion_tokens / cached_tokens / cost_usd / latency_ms / tool / args(脱敏) / success / error_code`。B4/B5 照此字段打，不许自造字段名。
- 验收：多任务并发 trace 不串（单测）；密钥字段打码单测；审计字段缺失有单测卡点。

### I3 错误码 + 基础库（`core/errors.py`、`core/money.py`、`core/timeutil.py`）

- 错误码冻结集合（只增不改）：`RISK_NO_SL(占位二期)/CIRCUIT_OPEN(占位)/LEVERAGE_LIMIT_EXCEEDED(占位)/ORDER_NOTIONAL_EXCEEDED(占位)/COOLDOWN_ACTIVE(占位)/REVERSE_NEEDS_CLOSE_FIRST/EXCHANGE_REJECTED/BALANCE_INSUFFICIENT/WATCH_* /IDEMPOTENT_REPLAY`。工具拒绝只返回码+detail，不抛裸串。
- `money.py`：`Decimal` 唯一金额类型，`to_decimal(str)->Decimal / to_db->规范串`，`to_decimal(float)` 直接抛；DB 一律 `DECIMAL(20,8)`（沿用 `sirius_min.sql`，martis 的 VARCHAR 方案废弃）；真相表存交易所原文数值、业务表存规范串（都进 DECIMAL 列，不存 raw 字符串）。
- `timeutil.py`：业务 UTC，DAO 边界转北京时间；`from_ms/to_ms/now_ms` 唯一出入口。
- 验收：三文件单测 100%。

### I4 DB 池 + 迁移（`infra/mysql/pool.py`、`db/migrate.py`）

- 移植 sirius-1 `pool.py`：`parse_mysql_url`（scheme/用户/库校验）+ `aiomysql.create_pool(min1/max5, autocommit=False, 超时10s)` + `ping(SELECT 1)` + `close`。
- 时区冻结：建连后执行 `SET time_zone='+08:00'`（aiomysql 无 init 钩子，在 `from_url` 建池后对每连接执行；sirius-1 pool 漏了这一步，必须补）；表用 `DATETIME(3)`；写入一律北京时间、读出经 `timeutil` 转 UTC；原始毫秒保留在各行时间列（不另存）。单测：写入已知 UTC 毫秒，读回差值 0。
- 迁移器：`sql/migrations/NNNN_*.sql` 按序执行 + `schema_version` 记录，单文件单事务，重复执行幂等。
- 验收：`ping` 单测（Fake池）；迁移重复跑不报错；连不上 DB 报错不泄密码。

### I5 交易所接入（`infra/binance/rest.py`、`rate_limiter.py`、`ws_market.py`）

- `rest.py`：移植 sirius-1 1038 行 facade（`_call` 走 `asyncio.to_thread`、`_jsonable/_raw_rows` 解包SDK模型、`exchange_info` 缓存校验symbol + Did-you-mean、`_signed_call` 串行锁 + 200ms 间隔、`place_order` 数量/价格按 LOT_SIZE/PRICE_FILTER 对齐、`new_algo_order` 仅 STOP_MARKET/TAKE_PROFIT_MARKET）。**本期删风控拦截，但保留**：symbol 严校验、数量价格对齐、reduceOnly透传（推断放 B4 工具层）。
- 幂等（新增，sirius-1 缺失）：`place_order` 加 `clientOrderId` 透传；B4 工具层按 `s-{trace[:8]}-{seq}` 生成（≤32 字符，`[A-Za-z0-9_-]`），`new_algo_order` 同理用 `clientAlgoId`；重试必须带同一 ID。单测：同 ID 重放不产生两笔（FakeBinance 侧按 ID 去重）。
- `rate_limiter.py`（新增，sirius-1 缺失）：asyncio 令牌桶，按权重扣减，每次读 `X-MBX-USED-WEIGHT-*` 回写；所有 REST 强制经装饰器；读/写分桶（写预留给下单）。
- `ws_market.py`：原样移植（`parse_mark_price_message` 严校验 + 非U本位拒绝、`build_mark_price_stream_url` 组合流、`updates` 指数退避重连 + `received_message` 重置计数、`subscribe` 支持同步/异步回调）。
- 验收：Fake SDK 下 facade 全接口单测；WS 用 Fake server 测断线重连 + 畸形报文拒绝；symbol 拼错提示 Did-you-mean 单测。

### I6 LLM 客户端 + failover（`llm/client.py`、`llm/failover.py`）

- 原样移植 sirius-1：`LlmConfig`（model/key/base_url/temperature 0-2/max_tokens互斥/timeout）+ `OpenAILlmClient.generate`（temperature/extra_body prompt_cache_key/tools，最多3次重试只对 408/409/429/5xx/超时，`Retry-After` 尊重，tool_calls 严格校验 id/name/JSON object，usage 兼容 OpenAI/DeepSeek/Anthropic 缓存字段）。
- 双协议：`protocol=chat`（默认，chat.completions）或 `responses`（Responses API，无状态全量回放，muse-spark 系用它；`max_tokens` 映射为 `max_output_tokens`），`OPENAI_PROTOCOL` / `OPENAI_BACKUP_N_PROTOCOL` 配置，主备可异构。
- `FailoverLlmClient`：主备按序试，配额错（402/429/quota字样）冷却 900s、普通错 120s；`active_provider` 可观测；全灭抛 `LlmFailoverError`。
- Token 预算（新增）：进程内 `BudgetCounter`（按天累计 prompt+completion，单价按 model 配置表估算，超 `SIRIUS_LLM_DAILY_BUDGET_USD` 默认 2 即停自主会话 → scan/manage 直接跳过，同步/watch 不受影响）+ 超限飞书 WARN。计数以 I2 审计日志为准，单测覆盖翻天逻辑。
- 验收：Fake OpenAI server 测重试/failover/冷却/usage 解析/超预算停会话；超时 120s 默认。

### I7 调度器骨架 + 通知抽象 + 测试基建

- 调度器：移植 sirius-1 `scheduler/jobs.py` 思想但抽成通用 `register(name, interval, coro, misfire/coalesce/max_instances=1)` + 同job锁防重叠 + 错峰启动 + 失败计数告警；优雅停机（SIGTERM→停新tick→等在途30s→关池）。任务与间隔冻结：`scan→SIRIUS_SCAN_INTERVAL_SECONDS / manage_position+manage_order→共用 SIRIUS_MANAGE_INTERVAL_SECONDS / sync→SIRIUS_SYNC_INTERVAL_SECONDS(60s interval，非 Cron)`；错峰：`scan→+0s / manage_position→+600s / manage_order→+1200s`（sync 与整点任务撞车时由限频器排队，scan/manage 顺延一个 tick，防权重叠加）。
- 单实例约束冻结：所有锁均为进程内（signed/K线/调度），**只允许单实例运行**；`runtime` 启动时抢 DB 锁（`settings` 插 `instance_lock`，抢不到直接退出），防双开双下单。分布式锁二期再做。
- 运维：`python -m sirius doctor`（DB ping / Binance test_connectivity+exchange_info / LLM list_models / 飞书连通，四路输出 OK/FAIL）+ `python -m sirius check`（脱敏配置打印）；`docker-compose.yml`（app+mysql，volume 持久化，healthcheck）随 I7 一起交付（systemd 二期）。
- 通知：`Notifier ABC(send(level,title,body,dedup_key))` + 飞书实现占位（真正推送放 B6）；三档 INFO/WARN/CRITICAL；同 key 60s 聚合（CRITICAL 不聚合）。
- `FakeBinance`（tests/fixtures）：实现 REST 子集（行情/余额/持仓/下单/撤单可编程成交或拒绝，按 clientOrderId 去重）+ 合成行情回放（正常/插针/断线）；B 阶段全部集成测试基于它，不碰真网。
- 验收：调度器“长任务重叠跳过”单测；`doctor` 四路 FAIL 场景单测；通知三档各一条（Fake sink）；FakeBinance 被 B4/B5 复用。

### 基建评审门（必须全绿才进 B）

`ruff + mypy(strict) + pytest + 脱敏检查 + Fake全过 + docker-compose up 干跑 + testnet test_connectivity/exchange_info 只读冒烟`。评审输出：冻结接口清单（config字段、pool/migrate API、rest/ws方法签名、llm generate签名、scheduler register签名、Notifier签名）。

## 4. P1 业务（基建冻结后开工）

| 任务 | 内容（只依赖基建冻结接口） | 验收 |
|---|---|---|
| B1 DDL+DAO | `sql/migrations/0001_init.sql` 7表（沿用 sirius_min.sql，金额 `DECIMAL(20,8)`，时间 `DATETIME(3)`）+ `dao/` 按表一文件纯CRUD（含 `claim_watch UPDATE...WHERE enabled=1`、`get_checkpoint`；**事务边界归 `commit_sync` 唯一持有**，DAO 方法只接受外部连接/事务对象，不自己开关事务） | 迁移幂等；claim 并发只一人抢到（单测） |
| B2 同步+FIFO | 移植 `memory/sync.py`（回退10min + 按时间/ID双游标分页 + 去重 + 窗口切分6天 + algo按行派生 + 事务成功才推进checkpoint）+ `settlement/service.build_fifo_history`（Decimal、全程纯函数、OPEN/FULL+UK） | FakeBinance 分页/重叠/失败不推进单测；FIFO 部分平仓/反向开仓单测 100% |
| B3 指标+K线缓存 | 指标纯函数移植（RSI-Wilder/ATR/BOLL/EMA/MACD/OBV，只给序列不给结论）+ `KlineCache`（F6.1：key symbol+interval、分档TTL、单key锁防击穿、一次拉大批量切片、hit/miss日志） | 指标与 sirius-1 输出对齐单测；并发同key只发一次API（单测）；命中率日志可查 |
| B4 Tools 24 | `@tool(code,desc,params,concurrency_safe)` 注册 + `execute` 参数校验 + `to_openai_specs`；Market 6/Account 4/Trade 11/Watch 3（定义见功能地图F6；`place_order/set_leverage` 接 `core/risk` 三硬上限 fail-closed，持仓推断 reduceOnly + `-4130` 友好提示，每次带 I5 的幂等 ID 并打进 I2 审计日志；`set_watch` 保留已达价拒绝/同向去重/持仓校验） | FakeBinance 下 24 工具集成测试全过；未知参数/缺参/非法枚举拒绝单测；同幂等 ID 重放单测；三上限拒绝单测 |
| B5 Brain | 移植 `brain/loop.py`（max_steps=64、读并行≤8/写串行、连续3次调用完全相同的工具则中断、超过最大步数则中断、无工具调用即停收工，审计按 I2 schema 打点，prompt 带小仓约束）+ prompts（system一句+user任务模板） | Fake LLM（预设tool_calls序列）测正常完成/重复调用中断/最大步数中断/异常参数 |
| B6 业务jobs+Watch+Runtime | B6.0 飞书绑定 CLI（`sirius-feishu-setup` 二维码绑定 + credential 落 MySQL settings，沿用 sirius-1，无它 Runtime 起不来）+ `business_jobs`（scan全市场/manage按symbol扇出并发4/空仓跳过）+ `watch_service`（on_price比对+claim+回唤Brain，TTL清扫+50上限，空 watch 时不订阅 WS，新 watch 30s 内生效，WS 断线重连后用 REST 补比一次防漏触发）+ B6.1 只读对账（positions/open orders/balance 三路，启动+每30min，以交易所为准+差异 CRITICAL，C1 验收依赖它）+ `runtime`（组装：pool→store→client→llm→brain→scheduler+sync按 `SIRIUS_SYNC_INTERVAL_SECONDS` 间隔跑+watch run+飞书埋点+信号优雅退出，对应 sirius-1 runtime.py，启动抢单实例锁）+ 真相同步CLI `sirius-sync` + 飞书 `/sethome /scan` 最小集 | Fake 全链路：scan下单→watch触发→manage调仓→sync落库→FIFO更新→对账 diff 告警；`python -m sirius doctor` 全绿；`python -m sirius` 干跑（testnet只读）不崩 |

## 5. C 联调验收

- C1：testnet 只读 24h（不调写工具）：同步无缺口、对账零差异（以交易所为准+告警）、调度零静默死亡、`doctor` 全绿。
- C2：小资金闭环 1周（≤30 USDT/笔，prompt 约束杠杆≤5x、开仓后挂保护单）：决策→下单→同步→FIFO 全链路可查，K 线缓存命中率>50%（只读阶段无 LLM 流量，命中率只在 C2 验收）；输出二期风控评审。

## 6. 不做（ frozen）

市况分类/打分/四引擎/Guardian/熔断/归因/回测/审计表落库/Web/Prompt热更。任何人以“顺手加个风控”改基建必须先更新本文并评审。


---

📡 free trading signals — daily picks → [https://194-242-56-10.sslip.io/m/gh](https://194-242-56-10.sslip.io/m/gh)
