# Phase 5.2 Agent Trace 持久化 / Trace API / 成本聚合 交付报告

- 交付日期：2026-12-12
- 交付范围：`model_calls` / `tool_invocations` / `task_events` 三张表、`src/trace/` 记录与查询服务、Trace 只读 API、模型用量 sink、节点归属与成本聚合
- 明确不包含：前端 Trace 瀑布图、token/成本卡片（5.3）；新供应商 SDK；LangGraph 架构调整
- 基线提交：`e933ff5`（`feat: Phase 5.1 model gateway`）
- 工作分支：`main`
- 结论先行：**在不改变任何既有 API URL、响应结构、SSE 语义和默认部署行为的前提下，新增可选的 Agent Trace：每次模型调用、工具调用和任务/节点事件都可写入内存或真实 PostgreSQL，并按任务、部门、模型聚合 token 与成本；Trace 默认关闭，关闭时读取接口返回空数据、不写库。**

---

## 1. 阶段目标与范围

### 1.1 来源

`docs/upgrade/AUDIT_AND_PLAN.md` Phase 5 要求：

> `LLMClient` 保持旧接口，内部委托 Gateway；现有节点不改调用方式。
> 每次 LLM 调用记录 token/成本。

Phase 5.1 已交付网关核心与 `UsageLedger`，但用量只存在于进程内账本。5.2 负责把观测数据落下来并提供查询：

- 模型调用：provider、model、token、成本、延迟、尝试次数、fallback、是否离线、token 是否为估算；
- 工具调用：工具名、成功/失败、错误、耗时、审计 ID、证据引用；
- 任务事件：任务生命周期与节点顺序；
- 查询：单任务完整 Trace、模型调用列表、工具调用列表、事件列表、成本聚合；
- 存储：内存（有上限）或真实 PostgreSQL。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 数据库 | `alembic/versions/0009_trace_records.py`：`model_calls`、`tool_invocations`、`task_events` |
| ORM | `src/db/models.py` 三个 Trace 模型，字段与迁移一致 |
| 上下文 | `src/trace/context.py`：请求 / 任务 / 部门上下文、当前节点、`trace_scope`、`node_scope` |
| 仓储 | `src/trace/repository.py`：内存实现（容量上限）+ PostgreSQL 实现 |
| 服务 | `src/trace/service.py`：记录、过滤、分页、成本聚合；写失败不影响主流程 |
| 运行时 | `src/trace/runtime.py`：`TRACE_ENABLED` / `TRACE_STORE` 单例与降级 |
| 集成 | `src/trace/integration.py`：`UsageLedger` sink、legacy 路径估算用量 |
| API | `src/api/routes/trace.py`：5 个只读端点，挂载到 `/api` |
| 接入 | `chat.py`、`chat_stream.py`、`audit.py`、`builder.py`、`observability.py`、`llm_client.py` |
| 配置 | `trace.enabled` / `trace.store` / `trace.max_records`；`.env.example` 同步 |
| 测试 | 25 条新单测 + 5 条真实 PostgreSQL 集成测试 |

### 1.3 本阶段明确不做

- 不做前端 Trace 页面、瀑布图、成本卡片（5.3）。
- 不新增权限码，复用 `tasks:read` / `tasks:write`。
- 不改变既有 API 路径、字段、状态码与 SSE 事件顺序。
- 不默认开启 Trace，不默认要求数据库。
- 不引入 OpenTelemetry、APM 或外部采集服务。
- 不做采样、跨进程聚合或长期归档策略。

---

## 2. 设计选择

### 2.1 观测数据与业务数据分离

Trace 使用三张独立 append-only 表，不复用 `tasks` / `audit_logs`：

- 业务表回答“任务结果是什么”，Trace 回答“这次任务是怎么跑出来的”；
- 模型调用量、节点事件量远大于业务任务量，独立表便于按 `request_id` 建索引和后续清理；
- 关闭 Trace 时业务表结构完全不变。

### 2.2 记录点贴近调用点，而不是在节点里手动埋点

```text
Node -> LLMClient.generate(...) -> Gateway -> UsageLedger.record(usage)
                                            -> sink -> TraceService.record_model_usage
Tool -> record_tool_calls(rows)             -> TraceService.record_tool_calls
Graph run -> task_started / stage / task_finished / task_failed events
```

- 模型调用通过 `UsageLedger.set_sink()` 接入，节点和 provider 代码零改动；
- 工具调用在既有审计写入处顺带镜像，避免再改所有工具；
- 节点事件由 `@observe` 统一产生，覆盖所有既有节点与工具阶段。

### 2.3 默认关闭 + 内存降级

`TRACE_ENABLED=false` 时：

- `get_trace_service()` 返回 `enabled=False` 的服务，不创建仓储；
- 所有记录方法是 no-op；
- 所有查询返回空列表 / 空成本；
- 不触碰数据库。

`TRACE_ENABLED=true` 且 `TRACE_STORE=postgres` 但数据库未配置时，记录一条一次性告警并回退到内存仓储，避免“打开 Trace 导致整个应用不可用”。

### 2.4 观测失败绝不影响业务

- `UsageLedger.record` 在锁外调用 sink，sink 异常只记日志；
- `TraceService._safe` 包裹每次写库；
- `observe` 的 stage 事件写入失败只记 debug；
- `audit.record_tool_calls` 的镜像写入单独 try/except。

因此数据库抖动、表缺失或序列化失败都不会让一次成功任务变成 500。

### 2.5 部门归属沿用 `DataScope`

- 记录时优先使用显式参数，其次使用 `TraceContext.department_id`；
- 查询时使用与业务读取相同的 `DataScope.for_user(user)`；
- 部门隔离账号只能看到本部门记录；超级管理员不受限。

---

## 3. 数据模型与迁移

### 3.1 `model_calls`

| 列 | 说明 |
| --- | --- |
| `id` | UUID 字符串主键 |
| `seq` | `BigInteger Identity`，数据库生成，保证稳定时序 |
| `department_id` | 可空，部门隔离 |
| `request_id` | 任务请求 ID，索引 |
| `task` | 任务文本（截断到 200 字符） |
| `node` | 产生调用的节点 / stage |
| `model` / `provider` | 实际使用的模型与 provider |
| `prompt_tokens` / `completion_tokens` / `total_tokens` | 用量 |
| `cost_usd` | 成本（Numeric，读出为 float） |
| `latency_ms` | 调用延迟 |
| `attempts` | 尝试次数 |
| `fallback_from` | fallback 来源模型 |
| `offline` | 是否离线 provider |
| `estimated_tokens` | legacy 路径的 token 是否为估算 |
| `created_at` | UTC ISO-8601 |

### 3.2 `tool_invocations`

`tool`、`ok`、`error`、`duration_ms`、`audit_id`、`evidence_ref`、`request_id`、`task`、`department_id`、`created_at`。`request_id` 建索引，`ok` 可过滤。

### 3.3 `task_events`

`type`、`node`、`status`、`data`（JSONB）、`request_id`、`task`、`department_id`、`created_at`。

本阶段写入的事件类型：

| 类型 | 产生位置 | 关键 data |
| --- | --- | --- |
| `task_started` | `DigitalEmployee.run` / SSE 路由 | `question_chars` |
| `task_finished` | `DigitalEmployee.run` / SSE 路由 | `route`、`answer_chars`、`total_ms`、`tool_calls` |
| `task_failed` | `DigitalEmployee.run` / SSE 异常分支 | `error`（异常类名） |
| `stage` | `observe` | `latency_ms` |

事件只记录元数据，不记录问题原文、答案原文、SQL 行、RAG chunk 或证据正文。

### 3.4 迁移与漂移检查

- 迁移 `0009_trace_records` 接在 `0008_workflow_runs` 之后；
- `alembic upgrade head` 在真实 PostgreSQL 上成功；
- `alembic check` 输出 `No new upgrade operations detected.`，ORM 与迁移一致；
- PostgreSQL 自建 checkpoint 表仍由 `alembic/env.py` 的 `_EXTERNAL_TABLES` 忽略。

---

## 4. 记录链路

### 4.1 模型调用（Gateway 路径）

1. Gateway 完成一次调用，构造 `Usage`（含 `node`、`fallback_from`、`attempts`）；
2. `UsageLedger.record` 更新进程内总量；
3. 若已附加 sink，则调用 `trace_usage_sink`；
4. `TraceService.record_model_usage` 从 `TraceContext` 补齐 `request_id` / task / department；
5. 写入仓储。

`LLMClient` 构造网关时自动 `attach_usage_sink(gateway)`；显式注入的 gateway 同样处理。

### 4.2 模型调用（legacy 单后端路径）

旧后端不产生 `Usage`。`LLMClient` 在调用结束后：

- 用 `estimated_usage` 从 prompt / completion 文本估算 token；
- 标记 `estimated_tokens=True`、`cost_usd=0`；
- 记录真实延迟、provider、model、当前节点。

这让“未开启网关”的部署也能看到调用量与延迟，同时不会伪造成本。

### 4.3 工具调用

`audit.record_tool_calls` 在完成既有审计写入后，把同一批脱敏行交给 `TraceService.record_tool_calls`。记录字段与审计保持可关联（`audit_id`、`evidence_ref`），但不复制原始业务数据。

### 4.4 任务与节点事件

- 阻塞式 `/api/chat`：路由绑定 department / task，`DigitalEmployee.run` 绑定 request id、记录 started / finished / failed；
- SSE `/api/chat/stream`：在异步路由体绑定上下文（原因见 §5.2），生成器结束时记录 finished / failed；
- `observe(stage)`：进入时绑定当前节点，退出时写 `stage` 事件与 `latency_ms`。

---

## 5. Trace 上下文与节点归属

### 5.1 上下文只覆盖显式传入字段

```python
set_trace_context(request_id=..., task=..., department_id=...)
```

`None` 表示“保留现有值”。这保证 chat 路由可以提前绑定 department，而 `DigitalEmployee.run` 只补 request id 和问题文本时不会把 department 覆盖成 `None`。

### 5.2 SSE 上下文必须在路由体绑定

Starlette 用 `iterate_in_threadpool()` 驱动 SSE 生成器，每次 `__next__()` 都会复制当前任务上下文。若在生成器内部第一次 `set`，后续节点看不到该值。因此 `chat_stream.py` 在返回 `StreamingResponse` 之前完成：

- `set_task_latencies(...)`（既有行为）；
- `set_trace_context(...)`；
- `set_model_task(...)`；
- `task_started` 事件。

### 5.3 节点归属

`observe(stage)` 进入时把 stage 写成当前 trace node，`LLMClient` 在调用方未显式传 `node` 时读取它。这样模型调用可自动归到 `intent`、`routing`、`answer_generation` 等阶段，而不需要改每个节点的调用签名。

### 5.4 回归修复：跨 Context 的 token reset

首次实现用 `ContextVar.reset(token)` 恢复节点，SSE 场景下 token 在第一个 `__next__()` 创建、在后续 `__next__()` 的上下文副本中 reset，抛出：

```text
ValueError: <Token ...> was created in a different Context
```

修复方式：`node_scope` 保存旧值并用 `set_trace_node(previous)` 恢复，不跨上下文使用 token。该修复让 8 条既有 SSE / 流式测试全部恢复，事件顺序、payload 与阶段耗时均未改变。

---

## 6. Trace API

所有端点挂载在 `/api`，需要登录，复用 `tasks:read`。分页端点返回 `X-Total-Count`。Trace 关闭时返回空数据而不是 404/500。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/trace/tasks/{request_id}` | 单任务事件 + 模型调用 + 工具调用 + 成本汇总 |
| GET | `/api/trace/model-calls` | 模型调用列表，支持 `request_id` / `task` / `model` |
| GET | `/api/trace/tool-invocations` | 工具调用列表，支持 `request_id` / `task` / `tool` / `ok` |
| GET | `/api/trace/events` | 事件列表，支持 `request_id` / `task` / `type` |
| GET | `/api/trace/costs` | token / 成本聚合，支持 `request_id` / `task` |

成本汇总结构：

```json
{
  "calls": 3,
  "prompt_tokens": 120,
  "completion_tokens": 60,
  "total_tokens": 180,
  "cost_usd": 0.0035,
  "by_model": {
    "a": {"calls": 2, "total_tokens": 150, "cost_usd": 0.003},
    "b": {"calls": 1, "total_tokens": 30, "cost_usd": 0.0005}
  }
}
```

部门账号查询时自动附加部门过滤；跨部门请求返回空集合。既有 `tasks`、`audit`、`workflows` 等路由未改动。

---

## 7. 配置与默认行为

`config/settings.yaml` / `.env.example` 新增：

```yaml
trace:
  enabled: false      # TRACE_ENABLED
  store: memory       # TRACE_STORE: memory | postgres
  max_records: 5000   # TRACE_MAX_RECORDS（内存仓储上限）
```

| 场景 | 行为 |
| --- | --- |
| 默认（`false`） | 不建仓储、不写库、查询返回空 |
| `true` + `memory` | 有上限的进程内记录，重启丢失 |
| `true` + `postgres` + 已配置库 | 持久化，重启保留 |
| `true` + `postgres` + 未配置库 | 告警一次并回退内存 |
| 非法 `store` | 告警一次并回退内存 |

---

## 8. 安全与权限

- API Key 仍只从环境变量读取，Trace 不记录请求头、密钥或完整 prompt；
- `model_calls.task` 截断到 200 字符，`node` 截断到 128，`request_id` 截断到 128；
- 工具记录沿用审计的脱敏结果，不额外引入原始行；
- 事件 `data` 只含字符数、路由、耗时、工具数量、异常类名；
- 查询复用 `DataScope`，部门隔离在服务层与路由层双重生效；
- 未新增权限码，避免破坏现有角色配置。

---

## 9. 测试与验证

### 9.1 静态检查

```text
python -m ruff check src tests alembic
All checks passed!
```

### 9.2 单元测试

```text
python -m pytest tests/unit -q
907 passed, 1 warning
```

新增：

- `tests/unit/test_trace_service.py`：19 条，覆盖用量记录、上下文回填、成本分组、工具过滤、事件顺序、关闭时 no-op、部门隔离、容量上限、sink 集成、legacy 估算、stage 事件、节点归属、上下文保留；
- `tests/unit/test_trace_api.py`：6 条，覆盖关闭时空数据、任务聚合、列表过滤与 `X-Total-Count`、成本过滤、部门隔离。

### 9.3 真实 PostgreSQL 集成

环境：`eae-postgres`（`127.0.0.1:55432`，数据库 `eae_test`），真实 PostgreSQL，非 SQLite。

```text
python -m pytest \
  tests/integration/test_postgres_infra.py \
  tests/integration/test_task_report_persistence.py \
  tests/integration/test_auth_rbac.py \
  tests/integration/test_department_isolation.py \
  tests/integration/test_approval_persistence.py \
  tests/integration/test_workflow_persistence.py \
  tests/integration/test_trace_persistence.py -q
69 passed, 2 warnings
```

`tests/integration/test_trace_persistence.py`（5 条）验证：

1. 三张表与关键列存在；
2. 模型调用写入、过滤、时序与成本聚合；
3. 工具与事件 round-trip；
4. 数据库引擎重启后记录仍可读；
5. `TraceService` 在 PostgreSQL 上端到端记录并查询。

### 9.4 迁移一致性

```text
python -m alembic upgrade head   # 0008_workflow_runs -> 0009_trace_records
python -m alembic check          # No new upgrade operations detected.
```

### 9.5 回归测试

此前 8 条 SSE / 流式测试因 `observe` 的跨上下文 reset 失败，修复后全部通过：

- `test_chat_and_stream_return_the_same_evidence_projection`
- `test_sse_event_sequence`
- `test_sse_completed_payload`
- `test_sse_completed_run_is_exported_as_report`
- 4 条 `test_phase6_stream_evidence.py`

事件顺序仍以 `task_started` 开始、`completed` 结束，payload 与阶段耗时不变。

---

## 10. 已知限制

- 内存仓储重启丢失，仅适合开发与演示；
- 未实现采样、保留期与归档；`TRACE_MAX_RECORDS` 只限制内存实现；
- PostgreSQL 写入为逐条同步，极高并发下可能成为瓶颈；本阶段以正确性优先；
- legacy 路径 token 为字符估算，已用 `estimated_tokens` 明确标记，成本记 0；
- 节点顺序通过 `stage` 事件还原，事件时间精度为应用侧 UTC 秒级字符串；
- live MinIO 仍不可用（Docker Hub 拉取失败），与本阶段无关，相关测试保持可选跳过。

---

## 11. 后续（Phase 5.3）

- 前端 Trace 瀑布图：按 `stage` / 模型 / 工具时间线展示；
- token、成本、延迟卡片与按模型分组；
- 任务详情页接入 `/api/trace/tasks/{request_id}`；
- 成本趋势与部门维度筛选；
- 保持 Trace 关闭时前端显示“未启用”而不是报错。

---

## 12. 结论与交付清单

Phase 5.2 在不改变既有接口和默认行为的前提下，把模型调用、工具调用和任务事件变成可查询、可聚合、可持久化的观测数据；关闭开关时完全回到旧行为，开启后单任务可完整还原执行过程与成本。

交付清单：

- [x] `model_calls` / `tool_invocations` / `task_events` 迁移与 ORM
- [x] `src/trace/` 上下文、仓储、服务、运行时、集成
- [x] 5 个 Trace 只读 API 并挂载
- [x] 模型 / 工具 / 任务 / 节点记录接入
- [x] 成本聚合与部门隔离
- [x] 配置与 `.env.example`
- [x] 25 条单测 + 5 条真实 PostgreSQL 集成
- [x] 907 条全量单测通过，ruff 通过
- [x] `alembic check` 无漂移
- [x] 既有 SSE / 流式行为回归修复
- [x] 本报告与 README 更新
