# 自动化 AI 开发小组 · 产品白皮书 / 构思文档

| 项 | 内容 |
|---|---|
| 文档名称 | AutoDev Squad — 自动化 AI 开发小组 白皮书 v0.1 Draft |
| 日期 | 2026-09-11 |
| 作者 | 需求方 + AI 架构助手 |
| 思想来源 | `sirius`（极简 LLM 工具驱动 + 真相表 + Brain/Tools/Watch/调度） / `deepseek-harness/dsh`（一切皆插件 + Capability三角色 + Agent-Team/SubAgent + Sandbox/Permission/Session） / `opencode`（build/plan双Agent + SessionV2 + Tool注册表 + Location作用域） |
| 目标读者 | 产品、架构、后端、前端、测试、运维、决策人 |
| 文档定位 | 本文档是**唯一功能来源**（Single Source of Truth）。PRD 只写结论，细节以本文为准。任何加功能/改门禁必须先更新本文并评审。 |

---

## 0. 一句话结论

做一个**7×24 无人值守、全链路可审计**的 AI 开发小组：人只做**需求录入 + 关键点审批 + 最终验收**，其余`需求拆分 → 用例生成 → 任务拆解 → 前后端并行开发 → 自动联调 → 后端接口测试(DB+curl) → 前端自动化测试 → 回归执行 → 交付`全部由 **Brain 群 + Tools（唯一执行通道）+ 真相账本 + 质量门禁（fail-closed）**自动完成。

> 对标 sirius 的一句话：`单Brain太重，改成一群小Brain；K线缓存改成代码上下文缓存；真相表改成需求/任务/测试账本；保护哨兵改成契约漂移哨兵。`

---

## 1. 背景、目标、非目标、成功标准

### 1.1 背景与痛点

1. 传统开发：需求→设计→开发→联调→测试→交付，串行、靠人盯、联调占 30%+ 时间，接口契约一改全线返工。
2. 现有 AI Coding（Copilot/Cursor/opencode 单体）：只能做**单点代码生成**，没有小组级分工、没有真相账本、没有自动联调与回归闭环，不敢直接交付。
3. 现有 Agent Harness（dsh 类）：插件强但偏通用对话/工具执行，缺**软件工程专用流水线**（需求账本、TDD 先行、FE/BE 双轨、DB+curl 双验证）。

### 1.2 目标（本期必须做到）

- **G1 全自动流水线**：从一条自然语言需求到可交付 MR/发布包，全程可无人值守跑通。
- **G2 双轨并行**：后端（API+DB）与前端（页面+联调）可并行开发，契约为界，Mock 先行。
- **G3 三层验证闭环**：契约联调（前后端对齐）+ 后端接口测试（DB 数据断言 + curl/HTTP 断言）+ 前端自动化测试（E2E/组件/视觉）+ 需求用例回归，全链路可查。
- **G4 每一行变更可审计**：需求→Epic→Story→Task→Commit→TestRun→Defect→Release 全链路 ID 串联，任何 LLM 决策可回放。
- **G5 质量门禁硬拦截（fail-closed）**：lint/typecheck/单测/覆盖率/契约一致性/安全扫描不过，禁止进入下一阶段，不靠 prompt 自觉。
- **G6 成本可控**：Token 预算 + 上下文缓存 + 增量执行，小需求分钟级、中需求小时级。

### 1.3 非目标（本期明确不做，二期再议）

- 不做多租户 SaaS、多项目资源调度、计费系统。
- 不做可视化低代码拖拽编排、不做产品原型 Figma 生成。
- 不做全自动上生产（本期到`可合并 MR + 预发布环境验证通过`为止，生产发布需人工一键确认）。
- 不做复杂组织权限（RBAC/SSO）、不做 Prompt 热更市场（提示词随版本冻结）。
- 不做性能压测/混沌工程/多语言大仓重构（二期）。

### 1.4 成功标准（退出标准）

| 阶段 | 标准 |
|---|---|
| Demo 可用 | 给定 1 个 CRUD 需求（如“用户管理增删改查+登录”），无人值守跑完全流程，产出前后端代码 + 联调报告 + 双测试报告，`doctor` 全绿 |
| 闭环可信 | 连续 5 个需求，需求用例通过率 ≥95%，后端接口测试通过率 100%，前端 E2E 通过率 ≥90%，误合入缺陷 0（门禁拦截率 100%） |
| 效率达标 | 同等需求，人均耗时下降 ≥60%；Token 成本 ≤ 人力成本 10%；缓存命中率 >50%（上下文/依赖） |
| 可运维 | 审计日志可回放任意一次决策；单实例锁防双跑；失败可重放（幂等 ID） |

---

## 2. 思想来源与借鉴映射（为什么是这个架构）

### 2.1 从 sirius 学什么（极简 + 真相 + 门禁）

| sirius 思想 | 映射到本项目 | 为什么拿过来 |
|---|---|---|
| Brain（唯一决策循环）+ Tools（唯一执行通道），LLM 不直调外部 | **Brain 群 + Tools 注册表**：所有文件/DB/HTTP/CI 操作必须走 Tool，LLM 只做决策 | 防幻觉直写、可审计、可拦截；prompt 约束不如代码硬拦截可靠 |
| 真相表 4 张 + FIFO 投影（交易所→MySQL 账本，LLM 挂了同步不受影响） | **工程真相账本 10 张表**（见 §6）：需求/任务/用例/代码变更/测试运行全部落库，与 LLM 解耦 | 唯一的对账依据；复盘、回归、交付都查账本不问 LLM 记忆 |
| KlineCache（同源、TTL 分档、单 key 锁防击穿、一次拉大批量切片） | **RepoContextCache**（见 §9）：`get_repo_context / analyze_code` 同源，AST+向量混合，按文件热度分档 TTL | scan 全市场≈全仓扫描，manage 逐标的≈逐模块改代码，不缓存必吃爆 token/限流 |
| 三定时 + WS 哨兵（scan 1h / manage 30min / sync 1min + 成交事件补 STOP） | **三调度 + 双哨兵**：`plan_tick（需求轮询）/ dev_tick（任务执行）/ sync_tick（账本同步 60s）+ contract_watch（契约漂移）+ ci_watch（流水线事件）` | 定时做批量事，事件做兜底；LLM 忘补的保护单≈LLM 忘改的契约/单测，由代码兜底 |
| 风控三硬上限 fail-closed（杠杆/保证金/名义，工具层拒绝） | **质量三硬上限 fail-closed**：`覆盖率/契约一致/安全红线`，工具层直接拒绝合入 | 质量不能靠 prompt 自觉，必须像风控一样硬执行 |
| 审计日志 schema 冻结（trace_id/tokens/latency/tool/args）+ BudgetCounter（超限停自主会话） | 原样移植：`llm_call/tool_call/brain_decision/sync_result/test_result` 五事件 + 每日预算超限停 dev_tick | 成本与复盘的生命线 |
| FakeBinance + doctor + 单实例 DB 锁 | **FakeRepo/FakeCI/FakeDB + doctor 四路 + 单实例锁** | B 阶段全部集成测试不碰真网真库；防双开双写 |

### 2.2 从 deepseek-harness（dsh）学什么（插件化 + 小组 + 安全）

| dsh 思想 | 映射到本项目 |
|---|---|
| Everything is a plugin（Cordis），Capability = Service 定义 / Provider / Consumer 三角色缺一不可 | Tools 与 Agent 全部插件化：`需求解析/任务规划/后端生成/前端生成/联调/测试`都是可插拔 Capability；加语言（Go/Java）只加 Provider，不改编排器 |
| agent-team + subagent delegation + todo_write + plan mode + workflow/worker-thread | **小组编排**：Planner 主 Brain fan-out 到 BE/FE SubAgent（并发≤4，类比 sirius manage 按 symbol 扇出）；`todo_write` 即 dev_tasks 账本；plan 模式只读做方案，build 模式才写码 |
| sandbox（E2B）+ permission presets + approval/interaction + guard（loop-hygiene/tool-timeout） | **安全执行**：所有`写文件/跑DB迁移/调外部HTTP/执行CI`必须在沙箱 + 权限预设 + 敏感操作人工审批；loop 加`重复调用中断/max_steps/工具超时` |
| session persistence/projection/telemetry/compaction + skill catalog | **长任务 Session**：一个需求一个 Session，可断点续跑、可回放、可压缩（compaction）防上下文爆炸；沉淀 Skill（如“SpringBoot CRUD Skill”“React 表单 Skill”）复用 |
| 纯 TS ESM + 严格门禁（coverage/lint/typecheck/doc-sync） | 照搬门禁哲学：基建先行冻结接口，业务只依赖抽象（见 §13） |

### 2.3 从 opencode 学什么（编码特化 + 会话模型）

| opencode 思想 | 映射到本项目 |
|---|---|
| build（全权限） vs plan（只读）双 Agent + general 子代理做复杂搜索 | **双模 Brain**：`plan_brain（只读：拆分/设计/用例）`与`build_brain（可写：生成/改码）`物理隔离；`explore_brain` 只做仓内搜索不改码 |
| SessionV2：prompt admission（ durable 入队）与 execution（调度执行）分离，Location 作用域，EventV2 回放 | **任务队列分离**：需求/任务先落库（admission），再由调度器捞起执行；支持`steer（追问）/queue（排队）`语义；按`repo/branch` Location 隔离防串仓 |
| Tool registry + permissions + filesystem + system-context 代数 | **工程 Tool 注册表**：文件/搜索/LSP/执行/浏览器全部走注册表 + 权限点；system-context 按`需求/契约/代码/测试`分片组装 prompt |
| Effect + Schema 校验 + 单测不 mock 实现 | **强校验**：Tool 参数 Schema 校验（Zod/JSON-Schema），非法枚举/缺参直接拒绝并记审计；测试测真实行为不抄逻辑 |

> 一句话总结选型：**用 sirius 的骨（Brain+账本+门禁），用 dsh 的筋（插件+小组+沙箱），用 opencode 的肉（编码 Tool+双模会话）。**

---

## 3. 总体架构（L0-L3）

```
                    ┌────────────────────────────────────────────┐
                    │ L0 感知与录入（人机界面 + 事件）           │
                    │  Web录入 / API录入 / Git Issue导入          │
                    │  plan_tick轮询 + 人工steer追问             │
                    └──────────────┬─────────────────────────────┘
                                   ▼
┌──────────────────────────────────────────────────────────────────┐
│ L1 Brain群（唯一决策者，分工不分权）                             │
│  PM拆分官 → 用例架构师 → 任务规划师 → BE/FE Dev → 联调官 → 测试官 → 发布官 │
│  plan只读 / build可写 / explore搜索 · SubAgent扇出并发≤4          │
└──────────────┬───────────────────────────────────────────────────┘
               │ 唯一执行通道（不走Tools不允许碰仓/库/网）
               ▼
┌──────────────────────────────────────────────────────────────────┐
│ L2 Tools（冻结清单 ~30个）+ RepoContextCache                     │
│  需求/任务/契约/代码/DB/curl/浏览器/CI 8组                       │
└──────────────┬───────────────────────────────────────────────────┘
               ▼
┌──────────────────────────────────────────────────────────────────┐
│ L3 落盘与验证（真相账本10表 + 门禁 + 通知）                      │
│  MySQL/Postgres账本 + 对象存储（产物/报告） + 飞书/邮件/企微埋点  │
│  sync_tick 60s对账 + contract_watch + ci_watch 哨兵              │
└──────────────────────────────────────────────────────────────────┘
```

### 3.1 与用户流程的对应（你提的 9 步）

```
需求录入(P0) → 自动分析拆分(P1) → 测试用例生成(P2) → 开发任务拆解(P3)
 → 执行开发计划FE/BE(P4) → 前后端自动联调(P5)
 → 后端接口自动化测试 DB+curl(P6) → 前端自动化测试(P7)
 → 测试用例执行回归(P8) → 交付(P9)
   │___________ plan_brain 只读 ___________│ │____ build_brain 可写 ____│ │__验证__│
```

- P0-P3 全部只读，不碰业务代码（对应 opencode plan 模式 + sirius scan 只读）。
- P4 才允许写码，且必须在沙箱分支（`ai/<req-id>-<task-id>`）+ 幂等 ID。
- P5-P8 全部 fail-closed：任一门禁红灯，禁止进入 P9，打回对应阶段（自动建 defect）。

---

## 4. 角色定义（AI 开发小组花名册）

类比真人小组 7 人，AI 侧 8 个 Brain + 2 个哨兵。每个 Brain = System（一句固定）+ Task 模板 + 允许的 Tools 白名单 + 输出契约。

| # | 角色 | 真人对标 | 模式 | 允许 Tools（白名单） | 输出物 | 并发 |
|---|---|---|---|---|---|---|
| R1 | PM 拆分官 `req_analyzer` | 产品/PO | plan只读 | 需求读、仓搜索、LSP、历史查询 | Epic/Story 树 + 验收标准AC | 1/需求 |
| R2 | 用例架构师 `test_architect` | 测试负责人 | plan只读 | 需求读、契约读、DB schema 读 | TestCase 集（含API+E2E+Gherkin）| 1/需求 |
| R3 | 任务规划师 `task_planner` | Scrum Master/架构师 | plan只读 | 读全量 + 依赖分析 | DevTask DAG（含FE/BE/联调/测试节点）| 1/需求 |
| R4 | 后端 Dev `backend_dev` | 后端 | build可写 | 后端写（脚手架/实体/Mapper/Service/Controller/迁移）+ 单测跑 | 分支+代码+单测+API实现 | ≤4/需求 |
| R5 | 前端 Dev `frontend_dev` | 前端 | build可写 | 前端写（路由/页面/组件/API Client/Mock）+ 构建 | 分支+页面+组件+联调Mock | ≤4/需求 |
| R6 | 联调官 `integrator` | 联调负责人 | build可写 | 契约对比、Mock Server、curl、DB 读、前端 dev server | 联调报告 + 契约diff + 缺口defect | 1/需求 |
| R7 | 后端测试官 `api_tester` | 后端测试 | build可写（测） | DB 断言、curl runner、覆盖率、Fuzz | API测试报告（含DB+curl双断言） | ≤4/需求 |
| R8 | 前端测试官 `ui_tester` | 前端测试 | build可写（测） | Playwright、组件测试、视觉对比、a11y | UI测试报告（含录屏/截图） | ≤2/需求 |
| R9 | 发布官 `release_mgr` | 发布经理 | build可写（受限） | 打包、MR 创建、CHANGELOG、产物上传 | MR + 发布单 + 回滚点 | 1/需求 |
| S1 | 契约哨兵 `contract_watch` | —（常驻，无LLM） | 代码 | OpenAPI diff、DB schema diff、类型diff | 漂移告警 + 自动defect | 常驻 |
| S2 | CI 哨兵 `ci_watch` | —（常驻，无LLM） | 代码 | Webhook/轮询 CI、测试结果回写 | 失败自动打回 + 通知 | 常驻 |

**关键约束（学 sirius）：**

- 读工具可并行 ≤8，写工具串行；连续 3 次调完全相同工具（含参数）则中断（防 LLM 空转烧钱）。
- `notify` 永不暴露给 LLM（系统埋点专用，防 LLM 伪造“测试通过”通知）。
- 数量/范围拍脑袋问题收回代码层：任务粒度、并发度、重试次数全部走配置，不由 LLM 自由定。

---

## 5. 端到端流水线详解（9 阶段，每阶段 DoD）

> 通用字段：每个阶段含`目的 / 输入 / Brain / 关键Tools / 输出 / 门禁DoD / 失败语义 / 人工点`。门禁不过 = fail-closed，不进入下一阶段。

### P0 需求录入（Requirement Intake）

- **目的**：把模糊的人话变成可追踪的账本行。不做任何拆分，只做清洗与确认。
- **输入**：自然语言（Web 表单/API/Issue 导入）+ 附件（原型图、API 文档、DB 表）+ 目标仓（repo/分支/ tech stack）。
- **处理**：去重（相似需求检索）→ 补全提问（缺角色/场景/验收标准则追问，最多 2 轮）→ 落库 `requirements`（status=RAW→CONFIRMED）。
- **Tools**：`create_requirement / get_requirement / search_similar_requirements / attach_artifact`。
- **输出**：`REQ-xxxx` + 原文快照 + 追问记录。
- **DoD**：必填（标题/背景/期望/验收口径/目标仓）齐全；重复需求被合并或关联。
- **失败语义**：信息缺失则 status=NEED_CLARIFY，人 steer 补齐后才放行（对应 opencode steer 语义）。
- **人工点**：确认录入无误（一键确认）。

### P1 需求自动分析拆分（Analysis → Epic/Story）

- **目的**：把 1 个 REQ 拆成可独立交付的 Epic→Story 树，每个 Story 有独立 AC（验收标准），可映射到前后端。
- **Brain**：R1 PM 拆分官（plan 只读，temperature 0.2）。
- **处理**：
  1. `get_requirement` 读原文 + `search_codebase / lsp_symbols` 看现仓能力（复用优先，新造其次）。
  2. 按 INVEST 切 Story：每个 Story 含`角色/目标/前置/范围（FE/BE/DB）/AC（Given-When-Then）/非功能（权限/审计/性能）`。
  3. 依赖排序 + 影响面标注（DB 迁移/ breaking change 预警）。
- **输出**：`EPIC-xxx / STORY-xxx` 行 + 依赖边 + AC 清单，落 `epics/stories` 表。
- **DoD**：每个 Story AC 可测试（必须能映射到 §P2 用例）；无孤儿 Story；breaking change 显式标红。
- **失败语义**：AC 不可测 → 打回 P0 补需求；仓内冲突（如表已存在）→ 自动关联现模块不新建。
- **示例**：`REQ-1001 用户管理` → `EPIC-11 账号体系` → `STORY-31 登录 / STORY-32 用户CRUD / STORY-33 角色授权`。

### P2 测试用例生成（Test-First，TDD 先行）

> 这是本系统与普通 AI Coding 的最大区别：**代码没写，用例先行**，P4 的 Dev 必须让这些用例变绿。

- **Brain**：R2 用例架构师。
- **输入**：Story + AC + 现有 OpenAPI/DB schema。
- **处理**：
  1. 三层用例：`API 用例（curl 级：method/path/headers/body/期望status+JSONPath+DB断言）` + `E2E 用例（Gherkin：Given-When-Then + 页面断言）` + `边界/异常（401/403/404/422/幂等/并发）`。
  2. 每个用例打标签：`P0冒烟 / P1主流程 / P2边界` + 归属（BE/FE/联调）。
  3. 生成可执行骨架（不是纯文档）：API 用例直接生成 `curl` + `pytest/http` 脚本骨架；E2E 生成 Playwright 骨架（含 selector 策略）。
- **Tools**：`generate_test_cases / validate_test_case（schema校验） / get_db_schema / get_openapi`。
- **输出**：`TC-xxx` 行（status=DRAFT→APPROVED），落 `test_cases` 表 + 骨架文件。
- **DoD**：每个 AC ≥1 个 P0 用例；API 用例含 DB 断言字段；E2E 用例含页面/元素定位；无不可执行用例（骨架必须能跑起来，哪怕先红）。
- **人工点**：P0 用例需人工一键批准（或配置自动批准阈值），P2 可自动过。

### P3 开发任务拆解（Task DAG）

- **Brain**：R3 任务规划师。
- **输入**：Story 树 + TestCase 集 + 仓现状（tech stack、目录约定）。
- **处理**：
  1. 按`后端→契约→前端→联调→测试`拓扑拆 Task：如`T-BE-01 建表迁移 / T-BE-02 User Entity/Mapper/Service / T-BE-03 Auth API / T-FE-01 登录页 / T-FE-02 用户列表页 / T-INT-01 联调 / T-TEST-01 回归`。
  2. 每个 Task 含`归属（BE/FE）/ 依赖 / 预估文件清单 / 验收（对应TC）/ 分支名`，生成 DAG，环则报错。
  3. 契约先行：若前后端依赖，先产 `OpenAPI diff + Mock Server Task` 置顶。
- **输出**：`TASK-xxx` DAG，落 `dev_tasks` 表（status=PENDING）。
- **DoD**：DAG 无环；每个 Task 绑定 ≥1 个 TC；每个 BE Task 声明 DB 变更；FE Task 声明路由/页面。
- **失败语义**：环/孤 task → 打回 P1 重拆；技术栈不匹配（如仓是 SpringBoot 却拆出 Django）→ Schema 校验拒绝。

### P4 执行开发计划（FE/BE 并行 Build）

> 学 sirius manage 按 symbol 扇出：**按 Task 扇出 SubAgent，并发≤4，空依赖优先跑**。

- **Brains**：R4/R5，build 可写，沙箱分支隔离。
- **输入**：Task 节点 + 对应 TC（红灯）+ RepoContext（经缓存）+ Skill（如 SpringBoot-MyBatisPlus Skill）。
- **处理（每个 Task 固定 6 步）**：
  1. `claim_task`（UPDATE...WHERE status=PENDING，防双抢，对标 sirius claim_watch）。
  2. 拉上下文（RepoCache 命中则 0 token 额外拉取）+ 生成/改码（小步提交，commit message 含 TaskID）。
  3. 自验证：BE 跑`单测+编译`，FE 跑`tsc+eslint+build`，不过不提交。
  4. 推送分支 + 上报 `code_changes`（commit/sha/文件清单）。
  5. 若依赖契约，先起 Mock：BE 未就绪 FE 用 Mock Server 跑通页面；BE 就绪后切真接口（见 P5）。
  6. 全程打 `tool_call` 审计 + 幂等 ID（`ai-{trace}-{seq}`，重试带同一 ID，防重复建表/重复提交）。
- **DoD**：分支存在且 CI 编译绿；单测新增覆盖该 Task TC（至少红转黄）；无密钥落日志；无全局可变状态/跨层直调（CR 红线，学 sirius DEV_PLAN）。
- **失败语义**：编译红 → 最多自修 3 轮，仍红则 status=BLOCKED + 自动建 defect 回 P3 重排；冲突 → rebase 失败转人工。

### P5 前后端自动联调（Integration）

- **Brain**：R6 联调官。
- **输入**：BE 分支（API 已起，dev/preview 环境 URL）+ FE 分支（页面已起）+ OpenAPI 快照 + Mock 契约。
- **处理**：
  1. 起双服务（docker-compose/testcontainers 预览环境，端口隔离）。
  2. `contract_check`：FE 实际请求 vs OpenAPI vs BE 实现三方 diff（method/path/字段/类型/枚举/必填），diff 非空则列缺口。
  3. `curl_smoke`：按 P2 的 P0 用例逐条 curl，录状态码/耗时/JSONPath。
  4. FE 用 Playwright 录制真实请求瀑布，标出 4xx/5xx/CORS/字段缺失。
  5. 缺口自动建 defect 并指派回 BE/FE Task（带复现 curl + 截图/日志），修完重跑直到 diff=0。
- **输出**：`integration_runs` 行 + 联调报告（含三方 diff 表 + 烟雾结果）。
- **DoD**：契约 diff=0；P0 烟雾 100% 绿；CORS/鉴权/分页/错误码对齐。
- **失败语义**：diff≠0 禁止进入 P6（fail-closed）；3 轮仍不对齐转人工仲裁（契约以哪边为准需人定）。

### P6 后端接口自动化测试（DB 数据 + curl 双断言）⭐

> 用户明确要求，这是本系统最硬的验证层。对标 sirius 真相同步“以交易所为准”：**以 DB 为准 + 以 HTTP 为准，双准才算过**。

- **Brain**：R7。
- **输入**：P2 的 API TC + 预览环境 + DB 连接（只读影子库/测试库）。
- **处理（每条 TC 固定 5 断言）**：
  1. **前置 DB 快照**：记相关表行数/关键行版本（防脏数据）。
  2. **curl 执行**：`method/url/headers/body` 真实打（经 `curl_runner` Tool，超时/重试可配），录 `status/headers/body/latency`。
  3. **HTTP 断言**：status + JSONPath（含类型/枚举/分页结构）+ 错误码规范（401/403/422 按约定）。
  4. **DB 断言**：直接查库验证（行存在/字段值/外键/软删/审计字段 created_by/updated_at；金额用 Decimal 不用 float，时间 UTC/北京双记，学 sirius money/timeutil）。
  5. **副作用清理**：删测试数据或回滚（事务/补偿），保证用例幂等可重放。
- **Tools**：`run_api_test(curl) / assert_db / snapshot_db / cleanup_test_data / fuzz_api（边界）`。
- **输出**：`api_test_runs`（每 TC 一行：请求/响应/断言明细/DB前后diff）+ 覆盖率。
- **DoD**：P0+P1 100% 绿；DB 断言 100% 绿（HTTP 绿但 DB 不对算红）；无脏数据残留；覆盖率增量 ≥阈值（如 80%）。
- **示例 TC**：`POST /api/users {name,phone}` → 期望 201 + `users` 表多一行且 phone 唯一 + `GET /api/users/:id` 可查 + 重复 phone 返回 422。

### P7 前端自动化测试（E2E + 组件 + 视觉）

- **Brain**：R8。
- **输入**：P2 的 E2E TC + FE 预览 URL + 联调通过的 BE。
- **处理**：
  1. Playwright 起真浏览器（Chromium/WebKit 双核，二期加移动端）：登录→CRUD→断言 URL/文案/表格行/Toast。
  2. 组件测试（Vitest/Jest）+ a11y（axe）+ 视觉回归（截图 diff，阈值可配）。
  3. 录屏/截图/轨迹（trace.zip）存对象存储，失败自动标出 selector + DOM 快照。
  4. flaky 控制：失败自动重跑 1 次，仍败才记红；同 selector 抖动记 flaky 不直接打回。
- **输出**：`ui_test_runs` + 报告（含录屏/截图/覆盖）。
- **DoD**：P0 E2E 100% 绿；a11y 严重 0；视觉 diff 在阈值内或人工豁免。
- **失败语义**：E2E 红 → 自动定位是 FE 还是 BE 契约问题，分诊回 P4/P5。

### P8 测试用例执行与回归（需求级）

- **处理**：把 P2 全量 TC（含 P6/P7 结果）按 Story 汇总成**需求级回归矩阵**：`Story × TC × 状态`，任一 P0 红则整需求红。
- **Tools**：`run_regression（汇总） / link_defect / verify_fix（修完重跑闭环）`。
- **DoD**：需求 P0 100% 绿，P1 ≥95%，无未关闭 P0 defect。
- **失败语义**：红则自动建 defect（带复现：curl/DB diff/录屏），指派回对应 Task，修完从 P4 重跑（增量，非全量）。

### P9 交付（Release）

- **Brain**：R9。
- **输入**：全绿矩阵 + 分支 + 报告。
- **处理**：
  1. 合并前门禁：`lint/type/test/coverage/contract/security` 六绿 + 人工一键批准（本期生产需人批，预发布可自动）。
  2. 产出：MR（含 Story/TC/报告链接）+ CHANGELOG + 产物（镜像/前端包）+ 回滚点（DB 迁移 down 脚本 + 镜像 tag）。
  3. 通知埋点（飞书/邮件）：需求卡（机会/动作/原因一句话，学 sirius 总结语）+ 报告链接，不暴露内部步数。
- **DoD**：MR 可合并（CI 绿）；回滚演练通过（down 脚本可执行）；账本 `releases` 落库。
- **人工点**：最终验收 + 合并/发布确认（YOLO 模式可配置自动，但默认需人）。

---

## 6. 数据模型（真相账本，10 张表）

> 学 sirius：7 张→本项目 10 张。**事务边界归唯一持有者**（DAO 只收外部连接，不自己开关事务）。金额 Decimal，时间 DATETIME(3)+毫秒，状态机只增不改枚举。

| 表 | 主键/UK | 关键字段 | 说明 |
|---|---|---|---|
| `requirements` | PK id, UK req_code | title, raw_text, target_repo, status(RAW/NEED_CLARIFY/CONFIRMED/DONE) | P0 账本，原文快照不可改 |
| `epics` | PK id, UK epic_code | req_id, title, scope | P1 |
| `stories` | PK id, UK story_code | epic_id, role/goal/ac_json, breaking_change bool | P1，AC 存 JSON |
| `test_cases` | PK id, UK tc_code | story_id, level(P0/P1/P2), kind(API/E2E/BOUNDARY), spec_json(s curl+db_assert / gherkin), status(DRAFT/APPROVED) | P2，spec 即执行依据 |
| `dev_tasks` | PK id, UK task_code | story_id, owner(BE/FE/INT/TEST), deps_json(DAG), branch, status(PENDING/RUNNING/BLOCKED/DONE) | P3/P4，claim 语义 |
| `code_changes` | PK id, UK(task_id, sha) | branch, files_json, commit_msg | P4，每次提交一行 |
| `integration_runs` | PK id | req_id, contract_diff_json, smoke_json, status | P5 |
| `api_test_runs` | PK id, UK(tc_id, run_id) | request_json, response_json, db_before/after_json, asserts_json, status | P6，双断言明细 |
| `ui_test_runs` | PK id, UK(tc_id, run_id) | steps_json, screenshots, video_url, asserts_json, status | P7 |
| `defects` | PK id | tc_id/task_id, repro_json(curl/db diff/录屏), severity, status(OPEN/FIXED/VERIFIED) | P5-P8 自动建 |
| `releases` | PK id, UK release_tag | req_id, mr_url, changelog, rollback_json, status | P9 |
| `settings` | PK key | value | 含 checkpoint、预算、单实例锁 `instance_lock` |

**状态机（核心 3 条，冻结）：**

```
REQ: RAW → NEED_CLARIFY → CONFIRMED → DONE
TASK: PENDING → RUNNING → (DONE | BLOCKED → PENDING重排)
DEFECT: OPEN → FIXED → VERIFIED (VERIFY跑P6/P7对应TC)
```

---

## 7. Tools 冻结清单（~30 个，唯一执行通道）

> 学 sirius 24 Tools + dsh Capability 三角色。读写标注：`safe`=只读可并行，`write`=串行。所有写带幂等 ID + 审计。

| 组 | Tool | 读写 | 说明 |
|---|---|---|---|
| 需求 | `create_requirement / get_requirement / search_similar_requirements` | write/safe | P0，相似度防重复 |
| 拆分 | `create_epic / create_story / link_dependency` | write | P1，DAG 环校验 |
| 用例 | `generate_test_cases / validate_test_case / get_test_cases` | write/safe | P2，Schema 校验不可执行拒绝 |
| 任务 | `create_task / claim_task / update_task_status / get_task_dag` | write | P3/P4，claim 原子 |
| 契约 | `get_openapi / diff_openapi / get_db_schema / diff_db_schema / start_mock_server` | safe | P3-P5，三方 diff |
| 代码BE | `scaffold_backend / edit_backend / run_backend_tests / apply_db_migration` | write | P4，脚手架+迁移含 down |
| 代码FE | `scaffold_frontend / edit_frontend / run_frontend_build / start_preview` | write | P4，build 红拒绝提交 |
| 搜索 | `search_codebase / lsp_symbols / get_file / get_repo_context` | safe | 全阶段，走 RepoCache |
| 联调 | `contract_check / curl_smoke / capture_frontend_traffic` | safe | P5 |
| 后端测 | `run_api_test(curl_runner) / assert_db / snapshot_db / cleanup_test_data / fuzz_api` | write(safe读) | P6，DB+curl 双断言 |
| 前端测 | `run_playwright / run_component_test / diff_screenshot / check_a11y` | write | P7，产物存对象存储 |
| 回归 | `run_regression / link_defect / verify_fix` | write | P8 |
| 发布 | `create_mr / build_artifact / write_changelog / rollback_point` | write | P9，需审批点 |
| 系统 | `doctor / sync_ledger / budget_check` | safe | 基建，不暴露 notify 给 LLM |

**约束（冻结）：**

- `notify_feishu/mail` 永不进 Tools（系统埋点专用）。
- `apply_db_migration` 必须带 down 脚本，否则拒绝；`edit_*` 必须在 `ai/*` 分支，否则拒绝。
- 所有网络调用超时 + 可注入 Fake（FakeRepo/FakeDB/FakeCI），单测不碰真网真库。

---

## 8. Brain Loop 与调度器（抄 sirius + dsh + opencode 作业）

### 8.1 Brain 极简设计（每个角色同模板）

- `system` 固定一句（缓存友好）：`You are AutoDev Squad {role}, driven by tools. Plan inside quality gates, do not bypass.` + 质量红线（覆盖率/契约/安全，随部署冻结）。
- `user` = `Task + Req/Story/Task 上下文 + 触发快照（契约diff/测试红单）`，中性描述不做行为诱导。
- `loop`：`max_steps=64`，读并行≤8、写串行；连续 3 次完全相同调用中断；超步中断；无工具调用即停，返回中文一句话总结（机会/动作/原因，不提内部步数）。
- LLM：OpenAI 兼容，主备双 key failover（429/5xx/超时切），temperature 0.2，超时 120s。
- 双模隔离：plan Brain 挂只读 Tools 白名单（写调用直接拒绝+审计）；build Brain 才挂写 Tools。

### 8.2 调度器（3 定时 + 2 哨兵，对标 sirius）

| 任务 | 频率 | 触发 | 流程 |
|---|---|---|---|
| `sync_tick` 账本同步 | 60s | APScheduler | 拉 CI/仓状态 → 去重 → 落库 → 推进 checkpoint。失败不推进，下轮重扫。无 LLM |
| `plan_tick` 需求轮询 | 5min | APScheduler | 捞 CONFIRMED 未拆 REQ → R1→R2→R3 链式跑，产 Epic/Story/TC/DAG |
| `dev_tick` 任务执行 | 按 DAG 事件 + 2min 轮询 | 调度 | 按拓扑扇出 R4/R5（并发≤4），空依赖先跑；BLOCKED 重排 |
| `contract_watch` | 常驻 | git push / 定时 diff | OpenAPI/DB schema diff≠0 → 告警 + 自动 defect，LLM 忘改由代码兜底 |
| `ci_watch` | 常驻 | CI webhook | 红则回写 task/defect + 通知，绿则推进 |

- 错峰：`plan +0s / dev +60s / sync独立`，防权重叠加；同 job 锁防重叠；优雅停机（停新 tick→等在途 30s→关池）。
- 单实例：启动抢 DB 锁（`settings.instance_lock`），抢不到直接退出，防双开双写。

---

## 9. 上下文与缓存（RepoContextCache，类比 KlineCache）

**问题**：plan 全仓扫 + dev 逐任务改码，会并发读同一文件/符号，LLM 上下文爆炸 + token 烧钱。

**设计（进程内单例，Tools 层唯一代码入口，不直读盘/直调向量库）**：

```
Brain并行调用 get_file / search_codebase / lsp_symbols
 → RepoContextCache.get(repo, rev, path/query)
 → 命中且新鲜（mtime/rev未变 + TTL未过期）→ 直接切片返回，0 次 IO/向量检索
 → 未命中 → 按key加锁（防击穿，同文件并发只读一次）
   → 一次拉大批量（整文件+AST符号+相邻200行），各调用方按需切片
```

- key：`(repo, rev, path)` / `(repo, rev, query_hash)`；value：归一化文本 + AST 符号 + mtime + fetched_at。
- TTL 分档（env 可调）：`热文件（近7天改过）→60s / 温文件→600s / 冷文件→3600s / 依赖锁文件→86400s`。
- 失效：只按 rev/mtime/TTL，不订阅 WS（要最新用 `get_file` 直读标记位，不走缓存）。
- 可观测：`cache_hit/miss/path` + trace_id；命中率 <50% 告警调 TTL（对标 sirius C2 验收）。

---

## 10. 质量门禁与沙箱安全（fail-closed + 审批）

### 10.1 六道硬门禁（工具层执行，prompt 绕不过）

| 门禁 | 执行点 | 阈值示例 | 失败动作 |
|---|---|---|---|
| lint/type | P4 提交前 | ruff/eslint/tsc 0 error | 拒绝 commit |
| 单测 | P4/P6 | 新增代码单测必须绿 | 拒绝 push |
| 覆盖率 | P6/P8 | 增量 ≥80%，全量不下降 | 拒绝进入 P9 |
| 契约一致 | P5 | diff=0 | 禁止进入 P6 |
| 安全 | P4/P9 | 密钥/高危依赖/注入 0 | 直接 BLOCKED + CRITICAL 通知 |
| 脏数据 | P6 | 测试后 DB diff=0（已清理） | 标红重跑 |

### 10.2 沙箱与权限（学 dsh）

- 所有写码/跑测试/调 curl/查 DB 在沙箱（Docker/testcontainers/E2B 二选一）+ 网络 egress 白名单。
- Permission presets：`只读（plan）/ 写分支（dev）/ 写库（tester，需审批）/ 发布（release，需人批）`四档。
- 敏感操作（`apply_db_migration / cleanup_test_data / build_artifact`）需人工或规则自动批，审计留痕。
- Guard：loop-hygiene（重复中断）+ tool-timeout（curl/浏览器 120s 超时）+ 预算超限停 dev_tick（学 sirius BudgetCounter）。

---

## 11. 可观测、审计、运维

- **审计 schema 冻结**（学 sirius I2）：`ts/trace_id/req_id/task_id/module/event(llm_call/tool_call/brain_decision/sync_result/test_result)/tool/args(脱敏)/success/error_code/tokens/cost/latency`。B/P 阶段照此打，不许自造字段。
- **trace**：入口（需求录入/调度 tick）生成 `trace_id（uuid8）`，经 contextvars 透传，多任务不串。
- **doctor**（学 sirius）：`DB ping / 仓连通 / LLM list_models / 浏览器/沙箱 / 通知连通`五路 OK/FAIL，`check` 打印脱敏配置。
- **通知埋点**（系统固定调用）：需求确认 / 拆分完成 / 联调 diff / 测试红绿 / 发布，INFO/WARN/CRITICAL 三档，同 key 60s 聚合（CRITICAL 不聚合）。
- **回放**：任一 `brain_decision` 可按 trace 重放（输入+工具序列+输出），用于定责与 Skill 沉淀。

---

## 12. 配置（env 直驱，见 `.env.example`，冻结字段）

必填：`DATABASE_URL / GIT_REPO_URL / GIT_TOKEN / OPENAI_API_KEY / OPENAI_BASE_URL / PREVIEW_BASE_URL / TEST_DB_URL`。
可选：`SQUAD_PLAN_INTERVAL=300 / SQUAD_DEV_INTERVAL=120 / SQUAD_SYNC_INTERVAL=60 / SQUAD_BRAIN_MAX_STEPS=64 / SQUAD_MAX_PARALLEL_DEV=4 / SQUAD_LLM_DAILY_BUDGET_USD=5 / SQUAD_COVERAGE_THRESHOLD=0.8 / SQUAD_CONTEXT_TTL_S（JSON分档） / PLAYWRIGHT_BROWSERS / SANDBOX_PROVIDER`。
脱敏：`__repr__` 不打 key/token；启动打印脱敏配置单测覆盖。

---

## 13. 里程碑（基建先行，业务后置，抄 sirius DEV_PLAN）

> 原则：**P0 基建必须先合入并达到“完美”门禁，P1 业务才允许开工**；业务只依赖基建冻结接口，不允许反向改基建。

```
S0 工程骨架（0.5天）
 → I1 配置 → I2 日志trace → I3 错误码+基础库 → I4 DB池+迁移
 → I5 仓接入（Git facade+限频） → I6 LLM+failover+预算 → I7 调度骨架+通知抽象+Fake三件套
 ═══ 基建评审（ruff+mypy+pytest+脱敏+Fake全过+doctor绿）═══
 → B1 DDL+DAO → B2 同步+状态机 → B3 上下文缓存+Skill
 → B4 Tools 30个 → B5 Brain群loop → B6 Jobs+Watch+Runtime+埋点
 → C 联调（只读24h → 小需求闭环1周）
```

| 任务 | 内容 | 验收 |
|---|---|---|
| S0 | `pyproject/uv` 或 `pnpm` 骨架 + `src/squad/{core,infra,db,llm,scheduler,notify,tools,brain,sync,application}` + `sql/migrations` + `docker-compose` | 空跑绿 |
| I1-I7 | 对标 sirius I1-I7，把 Binance 换成 Git/CI/DB/浏览器，把 K线换成 Repo 上下文 | Fake 下全绿 |
| B1 | 10 表 DDL + DAO（claim 原子 + 事务边界唯一） | 迁移幂等；并发 claim 只一人抢到 |
| B2 | sync_tick + 状态机 + defect 自动建 | 分页/重叠/失败不推进单测 |
| B3 | RepoCache + 2 个 Skill（BE-CRUD/FE-表单） | 并发同 key 只读一次；命中率可查 |
| B4 | 30 Tools + Schema 校验 + 幂等 ID | FakeRepo 下集成全过；非法参数拒绝 |
| B5 | 8 Brain loop + prompts（system一句+task模板） | Fake LLM 测正常/重复中断/超步中断 |
| B6 | plan/dev jobs + 双哨兵 + Runtime DI + 埋点 | Fake 全链路：录入→拆分→用例→任务→双轨→联调→双测→回归→MR |
| C1 | 只读 24h（不调写工具）：同步无缺口、对账零差异 | doctor 全绿 |
| C2 | 小需求闭环 1 周（≤3 Story）：全链路可查，缓存命中>50% | 需求 P0 100% 绿才交付 |

---

## 14. 风险与对策

| 风险 | 现状 | 对策 |
|---|---|---|
| LLM 拆分拍脑袋、AC 不可测 | 无评分器约束 | 低温 + 用例先行反压（AC 无 TC 则打回）+ 人批 P0 用例 |
| 契约漂移两边扯皮 | FE/BE 各说各话 | 以 OpenAPI 快照为准 + diff 即红 + 人仲裁一次即沉淀规则 |
| 测试 flaky 误报 | 浏览器/网络抖 | 失败重跑 1 次 + flaky 标记 + selector 多策略（role/testid 优先） |
| DB 脏数据串用例 | 并行跑测 | 影子库 + 前后快照 + 强制清理 + 事务隔离 |
| 上下文爆炸烧钱 | 全仓扫描 | RepoCache + compaction + 预算熔断（超限停 dev_tick） |
| 双跑双写 | 多实例 | DB 单实例锁 + claim 原子 + 幂等 ID |
| 安全（删库/泄密） | 写工具强 | 沙箱 + 四档权限 + 迁移需 down + 密钥不进日志（单测覆盖） |

---

## 15. 附录

### A. Task Prompt 模板（草案，英文是模型实际看到的）

- `req_analyzer`：`Read REQ + search_codebase for reuse. Output Epic/Story tree with testable AC (Given-When-Then). Flag breaking changes. If AC untestable, stop and ask.`
- `test_architect`：`For each Story AC, write P0 API (curl+db_assert) + E2E (Gherkin+selector) + boundary. Output executable skeletons, not prose. Reject unexecutable cases.`
- `task_planner`：`Build DAG: BE→contract→FE→integration→test. Bind each task to TCs. Fail on cycles or stack mismatch.`
- `backend_dev/frontend_dev`：`Claim task, use cached context, small commits with TaskID, self-verify (tests/build green) before push. Max 3 self-fix rounds.`
- `integrator`：`Diff FE traffic vs OpenAPI vs BE. curl_smoke P0. File defects with repro curl+screenshots. Block on diff!=0.`
- `api_tester`：`For each API TC: snapshot DB → curl → assert HTTP(JSONPath) + assert DB → cleanup. HTTP green + DB red = RED.`
- `ui_tester`：`Playwright real browser, assert URL/text/rows/toast. Record video/trace. Retry once for flaky.`
- `release_mgr`：`Gate on 6 greens + human approval. Produce MR+CHANGELOG+rollback point. One-line Chinese summary.`

### B. DDL 草案（节选，MySQL 方言，金额 Decimal/时间 DATETIME(3)）

```sql
CREATE TABLE requirements (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  req_code VARCHAR(32) NOT NULL UNIQUE,
  title VARCHAR(255) NOT NULL,
  raw_text MEDIUMTEXT NOT NULL,
  target_repo VARCHAR(255) NOT NULL,
  status ENUM('RAW','NEED_CLARIFY','CONFIRMED','DONE') NOT NULL DEFAULT 'RAW',
  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3)
);
CREATE TABLE dev_tasks (
  id BIGINT AUTO_INCREMENT PRIMARY KEY,
  task_code VARCHAR(32) NOT NULL UNIQUE,
  story_id BIGINT NOT NULL,
  owner ENUM('BE','FE','INT','TEST') NOT NULL,
  deps_json JSON NOT NULL,
  branch VARCHAR(255),
  status ENUM('PENDING','RUNNING','BLOCKED','DONE') NOT NULL DEFAULT 'PENDING',
  trace_id VARCHAR(16)
);
-- claim 原子：UPDATE dev_tasks SET status='RUNNING' WHERE task_code=? AND status='PENDING'
```

### C. 后端测试用例示例（DB+curl 双断言 JSON）

```json
{
  "tc_code": "TC-API-001",
  "request": {"method": "POST", "path": "/api/users", "body": {"name": "a", "phone": "13800000001"}},
  "expect_http": {"status": 201, "jsonpath": {"$.id": "string", "$.phone": "13800000001"}},
  "expect_db": {"table": "users", "where": {"phone": "13800000001"}, "assert": "exists && name='a'"},
  "cleanup": {"delete": {"table": "users", "where": {"phone": "13800000001"}}}
}
```

### D. 联调矩阵示例

| FE 请求 | OpenAPI | BE 实现 | 结论 |
|---|---|---|---|
| POST /api/users {name,phone} | 同左 + 201 + id | 同左 | ✅ |
| GET /api/users?page=1 | page/size 必填 | size 缺省 20 | ❌ defect→BE 补缺省或 FE 必传（人仲裁） |

---

## 16. 下一步（请决策）

1. 定技术栈首批：建议 `SpringBoot3+MyBatisPlus + React18+Vite + Postgres/MySQL + Playwright + pytest` 先跑通，再插件化扩 Go/Vue。
2. 定沙箱：本地 Docker Compose 先行，云上切 E2B/容器。
3. 定人工点：默认 `P2-P0用例批 + P9发布批` 两处需人，其余可配置自动。
4. 从 §13 S0 开工，先把基建门禁立起来，再进 B1。

> 本文档版本 v0.1，待你确认后可拆成 `PRD.md / FUNCTIONAL_MAP.md / DEV_PLAN.md / PROMPTS.md` 四件套（同 sirius docs 结构），直接进开发。


---

📡 daily picks: [https://194-242-56-10.sslip.io/m/gh](https://194-242-56-10.sslip.io/m/gh)
