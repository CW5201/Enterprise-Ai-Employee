# Phase 4.3 任务中心、工作流设计与 SSE 事件流交付报告

- 交付日期：2026-12-11
- 交付范围：工作流 SSE 事件流、Vue3 任务中心、Vue3 工作流设计器、前端 API 客户端与单测
- 明确不包含：可视化拖拽编辑器、用户自定义工作流持久化、事件全文检索、WebSocket
- 基线提交：`a9ade8b`（`feat: Phase 4.2 resumable workflows with interrupt/resume`）
- 工作分支：`main`
- 结论先行：**Phase 4.2 的暂停/恢复能力现在有了可操作的界面与实时反馈。任务中心可以启动工作流、跟踪事件流、恢复/取消/重试运行；工作流设计页以只读方式展示声明式步骤流水线。SSE 端点在服务端先回放历史事件、再轮询到终态，前端用 fetch + ReadableStream 消费，无需轮询接口。既有 API、RBAC 与 LangGraph 架构未改变。**

---

## 1. 阶段目标与范围

### 1.1 来源

`docs/upgrade/AUDIT_AND_PLAN.md` Phase 4 要求：

> Task Center / Workflow Designer 前端；运行状态与事件可视化；
> SSE 事件推送；审批前不执行、审批后恢复。

Phase 4.1 交付了持久化审批队列，Phase 4.2 交付了 LangGraph 暂停/恢复、运行/事件持久化与 `/api/workflows/*`。4.3 补齐最后一公里：让用户能看见并操作这些运行。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| SSE 端点 | `GET /api/workflows/runs/{id}/events/stream` |
| SSE 帧协议 | `workflow_event` / `run_status` / `run_finished` / `run_missing` |
| 前端页面 | 任务中心 `/workflows`、工作流设计 `/workflows/designer` |
| 前端 API | `src/api/workflows.ts`：REST、生命周期纯函数、SSE 解析与消费 |
| 客户端扩展 | `client.post` 可选 headers（`Idempotency-Key`） |
| 路由/导航 | 新增两条路由与侧边栏入口 |
| 测试 | 后端 SSE 单测 2 条；前端生命周期/解析单测 10 条 |

### 1.3 本阶段明确不做

- 不做拖拽式 / 可编辑的 Workflow Designer（当前自定义工作流尚未持久化）。
- 不新增 RBAC 权限码（复用 `tasks:read` / `tasks:write`）。
- 不改变既有 API URL、响应结构、审批语义或 LangGraph 图结构。
- 不引入 WebSocket 或前端轮询接口；SSE 以服务端推送为准。
- 不升级无关前端 / 后端依赖。

---

## 2. 设计选择

### 2.1 为什么用 SSE 而不是 WebSocket

工作流事件是**单向、append-only** 的运行轨迹，天然适合 Server-Sent Events：

- 浏览器原生支持断线重连语义（本实现由前端显式控制重连时机）；
- 复用既有 `StreamingResponse` + `text/event-stream` 模式（与 `/api/chat/stream` 一致）；
- 不需要双向通道，也不引入额外基础设施。

`EventSource` 只支持 GET 且不能带自定义鉴权头，因此前端沿用 `apiUrl()` + `fetch` + `ReadableStream` 的方式消费。

### 2.2 先回放、后轮询

SSE 端点不直接订阅进程内事件总线，而是以**事件日志为唯一真相**：

1. 从 `offset = 0` 读取已有事件并逐条推送；
2. 用已推送数量作为稳定游标（事件 append-only，计数即游标）；
3. 每 `poll_seconds`（默认 1s，允许 0.1–10s）读取运行状态；
4. 状态变化时推送 `run_status`；
5. 终态（`succeeded` / `failed` / `cancelled`）时推送 `run_finished` 并结束；
6. 运行不存在时推送 `run_missing` 并结束。

这样即使客户端晚于运行开始才连接，也不会丢失历史事件；服务重启后只要运行与事件已持久化，新连接同样能完整回放。

### 2.3 同步仓储读取放入线程

`runner.events()` / `runner.get_run()` 是同步接口（内存或 SQLAlchemy 同步会话）。在 `async def` 生成器中直接调用会阻塞事件循环，尤其 PostgreSQL 模式下影响其他请求。因此使用 `asyncio.to_thread(...)` 执行，保持单进程多请求的响应性。

### 2.4 终态即结束，避免连接悬挂

只在终态结束流，不在 `waiting_approval` 结束：审批通过后运行会继续，连接需要继续接收后续事件。前端在用户关闭抽屉或组件卸载时通过 `AbortController` 主动断开。

### 2.5 前端生命周期判定集中为纯函数

`statusText` / `statusTag` / `canResume` / `canCancel` / `canRetry` / `isTerminalStatus` 都是无副作用的纯函数，既供页面模板使用，也便于单元测试。SSE 帧解析同样独立为 `parseWorkflowStreamFrame`，不依赖 DOM。

---

## 3. SSE 协议

### 3.1 端点

```text
GET /api/workflows/runs/{run_id}/events/stream?poll_seconds=1.0
```

- 权限：`tasks:read`（`require_permission`）。
- 开关：`WORKFLOWS_ENABLED=false` 时返回 503。
- 隔离：运行不存在返回 404；跨部门返回 403。
- 响应头：`Cache-Control: no-cache`、`Connection: keep-alive`、`X-Accel-Buffering: no`。

### 3.2 帧格式

每一帧都是单行 `data: {json}\n\n`：

| `type` | 载荷 | 说明 |
| --- | --- | --- |
| `workflow_event` | `event` | 单条运行事件（`id` / `type` / `step_id` / `status` / `data` / `created_at`） |
| `run_status` | `run` | 运行状态变化时的快照 |
| `run_finished` | `run` | 终态快照，随后关闭流 |
| `run_missing` | `run_id` | 运行在流式期间消失，随后关闭流 |

事件载荷在写入时已脱敏，SSE 不再二次暴露敏感字段。

### 3.3 终止条件

```text
run.status ∈ {succeeded, failed, cancelled}  -> run_finished + return
run 不存在                                   -> run_missing + return
客户端断开 (request.is_disconnected)          -> return
```

---

## 4. 前端页面

### 4.1 任务中心 `/workflows`

- **启动**：按工作流定义卡片选择，输入 JSON 参数；支持解析失败提示。
- **运行列表**：状态筛选、创建/结束时间、当前步骤、发起人。
- **操作**：详情、恢复（`waiting_approval` / `running`）、取消（非终态）、重试（`failed` / `cancelled`）。
- **详情抽屉**：状态、当前步骤、线程 ID、重试来源、输入 / 结果 JSON、事件时间线。
- **实时跟踪**：非终态运行自动连接 SSE；事件按 ID 去重追加；终态停止。
- **审批联动**：`waiting_approval` 时提示并可跳转审批中心；启动后如进入等待审批会弹出提示。
- **深链**：`/workflows?workflow=<key>` 自动打开对应启动对话框（供设计器跳转）。

### 4.2 工作流设计 `/workflows/designer`

- 左侧工作流定义列表，右侧只读流水线。
- 每个步骤展示：序号、步骤 ID、技能（含版本）、失败策略（终止 / 跳过）、描述、执行条件、输入映射。
- 「在任务中心启动」跳转 `/workflows?workflow=<key>`。
- 当前为**只读预览**：不提供编辑、保存或发布，避免在定义持久化前制造不可信的编辑入口。

### 4.3 导航

侧边栏在「审批中心」之后新增：

- 任务中心（`Operation` 图标）
- 工作流设计（`Share` 图标）

路由：

| 路径 | 名称 | 标题 |
| --- | --- | --- |
| `/workflows` | `workflows` | 任务中心 |
| `/workflows/designer` | `workflow-designer` | 工作流设计 |

---

## 5. 前端 API 客户端

`src/frontend/Vue3/src/api/workflows.ts`：

### 5.1 REST

- `listWorkflows()`
- `listRuns({ status, workflowKey, limit, offset })`
- `startRun(key, inputs, idempotencyKey?)`
- `getRun(id)`
- `listEvents(id, limit)`
- `resumeRun(id)` / `cancelRun(id)` / `retryRun(id)`

### 5.2 纯函数

- `isTerminalStatus(status)`
- `canResume(status)`：仅 `waiting_approval` / `running`
- `canCancel(status)`：所有非终态
- `canRetry(status)`：仅 `failed` / `cancelled`
- `statusText(status)` / `statusTag(status)`

### 5.3 SSE

- `parseWorkflowStreamFrame(frame)`：解析单帧，支持多 `data:` 行拼接，非法 JSON 返回 `null`。
- `streamRunEvents(id, handlers, signal?)`：fetch + `ReadableStream`，按 `\n\n` 分帧，回调 `onFrame` / `onError` / `onDone`，`AbortController` 可取消。

`client.post` 新增可选 `headers` 参数，`startRun` 用它透传 `Idempotency-Key`；未传时与旧行为完全一致。

---

## 6. 代码结构

| 文件 | 改动 |
| --- | --- |
| `src/api/routes/workflows.py` | 新增 `stream_run_events`、`_stream_frames`、`_sse` |
| `src/frontend/Vue3/src/api/workflows.ts` | 新增 REST / 纯函数 / SSE 客户端 |
| `src/frontend/Vue3/src/api/client.ts` | `post` 支持可选 headers |
| `src/frontend/Vue3/src/api/workflows.test.ts` | 新增 10 条单测 |
| `src/frontend/Vue3/src/views/workflows/WorkflowsView.vue` | 任务中心 |
| `src/frontend/Vue3/src/views/workflows/WorkflowDesignerView.vue` | 工作流设计 |
| `src/frontend/Vue3/src/types/index.ts` | 新增 Workflow 类型与 SSE 帧类型 |
| `src/frontend/Vue3/src/router/index.ts` | 新增两条路由 |
| `src/frontend/Vue3/src/components/Sidebar.vue` | 新增两个入口 |
| `tests/unit/test_workflows_api.py` | 新增 2 条 SSE 单测 |
| `docs/upgrade/PHASE4_3_REPORT.md` | 本报告 |
| `README.md` | Phase 4.3 说明 |

未修改：工作流定义/执行器、审批队列、LangGraph 版本、既有 API 响应结构、既有 SSE 端点、RBAC 权限码。

---

## 7. 配置

本阶段不新增后端配置项。复用：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `WORKFLOWS_ENABLED` | `false` | 关闭时定义列表为空、生命周期与 SSE 返回 503 |
| `WORKFLOWS_STORE` | `memory` | 事件回放来源：`memory` / `postgres` |
| `WORKFLOWS_CHECKPOINTER` | `memory` | 暂停恢复检查点 |
| `WORKFLOWS_EVENT_LIMIT` | `2000` | 事件接口默认上限参考 |

SSE 的 `poll_seconds` 为请求级查询参数，默认 1s，范围 0.1–10s，不需要全局配置。

---

## 8. 安全与边界

- **权限复用**：SSE 仅需 `tasks:read`，不新增权限码，避免破坏既有 `permissions == 5` 断言。
- **部门隔离**：流开始前执行与详情接口相同的 `DataScope.allows()` 校验。
- **开关一致**：`WORKFLOWS_ENABLED=false` 时 SSE 返回 503，不泄露运行信息。
- **脱敏**：事件在写入时脱敏；SSE 只转发已脱敏事件。
- **无副作用**：SSE 是只读通道；恢复 / 取消 / 重试仍走原有 POST 端点与权限。
- **连接管理**：客户端 `AbortController` 与 `request.is_disconnected()` 双重保护，避免悬挂连接。
- **密码不入库不入日志**：沿用 Phase 4.2 的配置读取方式。

已知边界：

- 事件流为“回放 + 轮询”，不是进程内推送；轮询间隔内可能出现毫秒级延迟，默认 1s 足够任务中心使用。
- 单个流最多持续到运行终态；`waiting_approval` 可长时间保持连接，部署在反向代理后需确保读超时大于等待时间，或由前端在需要时重连。
- 只读设计器不提供编辑；自定义工作流持久化留待后续阶段。

---

## 9. 测试

### 9.1 后端 SSE 单测

新增 2 条（`tests/unit/test_workflows_api.py`）：

1. `test_replays_events_and_finishes`：启动一个已成功运行，直接消费
   `stream_run_events(...).body_iterator`，断言回放包含 `run_started` /
   `step_succeeded`，最后一帧为 `run_finished` 且状态 `succeeded`。
2. `test_disabled_stream_is_503`：`WORKFLOWS_ENABLED=false` 时返回 503。

### 9.2 前端单测

新增 `src/frontend/Vue3/src/api/workflows.test.ts`（10 条）：

- 终态判定；
- `canResume` / `canCancel` / `canRetry`；
- `statusText` / `statusTag`；
- SSE 帧解析：单行、多行 `data:`、无 data、非法 JSON。

### 9.3 命令与结果

```powershell
# 后端
python -m ruff check src tests alembic          # All checks passed
python -m pytest tests/unit -q                  # 863 passed

# 前端（src/frontend/Vue3）
npm run type-check                              # 通过
npm run test                                    # 8 files / 37 tests passed
npm run build                                   # 构建成功
```

---

## 10. 验证结果汇总

| 项 | 结果 |
| --- | --- |
| `ruff check src tests alembic` | All checks passed |
| `pytest tests/unit -q` | 863 passed |
| 工作流单测 | 13 passed |
| 工作流 API/SSE 单测 | 13 passed |
| 前端 `type-check` | 通过 |
| 前端 `test` | 8 文件 / 37 条通过 |
| 前端 `build` | 成功（仅既有 chunk 体积提示） |
| 既有 API / SSE / RBAC | 未改变 |

Phase 4.2 的真实 PostgreSQL 结果（64 passed、`alembic check` 干净）在本阶段未回退；4.3 的后端改动只新增只读 SSE 端点。

---

## 11. 未完成项与后续

- 可编辑 / 可持久化的自定义 Workflow Designer。
- 事件分页、按步骤筛选、运行对比。
- 可选：将轮询升级为进程内事件总线或 LISTEN/NOTIFY，降低延迟。
- 可选：SSE 断线自动重连与 `Last-Event-ID` 语义。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备。** Phase 4.3 的 SSE 端点、任务中心、工作流设计页、前端 API 与单测均通过；后端 863 条单测、前端 type-check/test/build 全部通过；本阶段提交后工作区保持干净。

### 12.2 下一阶段

按升级方案继续 Phase 5（或用户指定的下一阶段）：在现有工作流 / 审批 / 事件底座上扩展能力，保持既有 API 与语义不变。

### 12.3 停止条件

若出现以下情况应停止并修复：SSE 泄露未脱敏数据、跨部门可读取他人运行、审批前发生能力调用、前端构建或既有单测回归、`WORKFLOWS_ENABLED=false` 时仍可访问运行数据。
