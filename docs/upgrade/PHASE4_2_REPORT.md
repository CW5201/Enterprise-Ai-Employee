# Phase 4.2 LangGraph 暂停/恢复与运行事件持久化交付报告

- 交付日期：2026-12-11
- 交付范围：`src/workflows/` 工作流引擎、LangGraph `interrupt()` / `Command(resume=...)`、`workflow_runs` / `workflow_events` 表与迁移、`/api/workflows/*`、单测与真实 PostgreSQL 测试
- 明确不包含：Workflow Designer / Task Center 前端（4.3）、用户自定义工作流编辑器、SSE 事件推送（4.3）
- 基线提交：`9cd7ab9`（`feat: Phase 4.1 persistent approval queue`）
- 工作分支：`main`
- 结论先行：**工作流步骤现在可以在高风险技能执行前真正“暂停”，审批通过后从 PostgreSQL 检查点“恢复”，且暂停/恢复跨进程重启仍然有效。每次暂停只产生一次 `interrupt()`，恢复后重新读取审批队列；技能只在全部审批通过后执行一次，避免重复副作用。默认内存存储与内存检查点，不改变既有部署行为。**

---

## 1. 阶段目标与范围

### 1.1 来源

`docs/upgrade/AUDIT_AND_PLAN.md` Phase 4 要求：

> LangGraph `interrupt()` / `Command(resume=...)` 暂停恢复；运行与事件持久化；
> 高风险步骤审批前绝不执行，审批后恢复执行。

Phase 4.1 已交付持久化审批队列与 `/api/approvals`，但“恢复执行”仍依赖调用方用同一 `run_id` 重新跑 Skill。4.2 用 LangGraph 检查点把“暂停”和“恢复”做成一等公民，并提供工作流运行与事件 API。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 数据库 | `workflow_runs` / `workflow_events` 表 + Alembic `0008_workflow_runs` |
| 模型 | `WorkflowRunRecord`、`WorkflowEventRecord` |
| 工作流定义 | `WorkflowDefinition` / `WorkflowStep` / `WorkflowRegistry` |
| 执行引擎 | `WorkflowRunner`：LangGraph 图、`interrupt()`、`Command(resume=...)` |
| 检查点 | `CheckpointerFactory`：内存 / `AsyncPostgresSaver` |
| 存储 | `WorkflowRepository` 协议 + PostgreSQL / 内存实现 |
| API | 定义列表、启动、运行列表/详情、事件、恢复、取消、重试 |
| 内置工作流 | 4 个单步骤工作流（周报、经营分析、会议、任务催办） |
| 测试 | 工作流单测 13 条、API 单测 11 条、真实 PostgreSQL 10 条 |

### 1.3 本阶段明确不做

- 不实现 Workflow Designer / Task Center 页面（4.3）。
- 不实现 SSE 事件推送（4.3）。
- 不新增 RBAC 权限码（复用 `tasks:read` / `tasks:write`）。
- 不修改 LangGraph 核心架构、既有 Agent 图、SSE、MCP。
- 不改变既有 API URL、响应结构；新端点默认因 `WORKFLOWS_ENABLED=false` 而不可见。

---

## 2. 设计选择

### 2.1 工作流 = 技能序列

一个工作流是一组有序步骤，每个步骤运行一个已发布 Skill：

```text
WorkflowDefinition
  └── WorkflowStep(id, skill, version?, inputs, when?, on_error?)
```

这样 Skill 仍是唯一的“副作用执行单元”：工作流负责编排，Skill 负责能力编排。定义是纯数据，不允许任意 Python，避免把工作流变成代码执行入口。

### 2.2 一次执行只调用一次 `interrupt()`

LangGraph 的恢复值按“节点内 `interrupt()` 调用位置”匹配，而不是按业务 ID。实测表明：

- 一个节点在一次执行中调用两次 `interrupt()`，第二次会误消费第一次的恢复值；
- 恢复时若跳过已审批的 `interrupt()`，剩余的 `interrupt()` 会错位拿到恢复值。

因此实现遵循两条规则：

1. **每个节点每次执行最多一次 `interrupt()`**；
2. 恢复后重新读取审批队列；若仍有 `pending`，节点返回 `waiting_approval`，条件边**自环**回同一节点，下一次执行再次 `interrupt()`，形成“新的一次暂停”。

这让一个工作流步骤可以依次等待多个高风险 Skill 步骤的审批，而不会错配恢复值。

### 2.3 执行前预审批整个 Skill

Skill 内部可能有多个高风险步骤，且后面的步骤可能依赖前面步骤的输出。若在 Skill 执行到一半时暂停，恢复后重新执行 Skill 可能重复发送第一封邮件。

本阶段采用“执行前预审批”：运行 Skill 前，先对**所有可能执行**的高风险 Skill 步骤向审批队列请求/检查审批；条件依赖尚未产生的输出时按“可能执行”处理（deny-safe）。全部 `approved` 后 Skill 只运行一次。若 Skill 执行时仍意外返回 `approval_required`，直接判定失败而不是恢复，避免重复副作用。

### 2.4 默认内存、可切 PostgreSQL

`workflows.store` 默认 `memory`，`workflows.checkpointer` 默认 `memory`：

- 进程内可暂停/恢复，无需新增基础设施；
- 设 `store=postgres` 且数据库已配置时，运行与事件持久化；
- 设 `checkpointer=postgres` 且数据库已配置时，`waiting_approval` 的检查点写入 PostgreSQL，跨重启恢复。

数据库未配置时记录警告并回退内存，与 Phase 1.2 / 4.1 的选择逻辑一致。

### 2.5 幂等键与状态机

运行状态：

```text
pending -> running -> (waiting_approval -> running)* -> succeeded | failed
                                                     \-> cancelled
```

- `idempotency_key` 唯一（允许多个 NULL）：重复提交返回首次运行，不执行第二次。
- `cancel` 幂等；对已 `succeeded/failed` 的运行返回 409。
- `retry` 仅允许 `failed/cancelled`，克隆定义与输入并记录 `retry_of`。

---

## 3. 数据库设计

迁移：`alembic/versions/0008_workflow_runs.py`，`down_revision = 0007_skill_approvals`。

### 3.1 `workflow_runs`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `varchar(36)` PK | 运行 ID |
| `seq` | `bigint identity` unique | 列表稳定排序 |
| `department_id` | `varchar(36)` FK → `departments.id` | 部门隔离，删除置 NULL |
| `workflow_key` | `varchar(128)` | 工作流 key |
| `workflow_name` | `varchar(128)` | 名称快照 |
| `definition_version` | `integer` | 定义版本 |
| `status` | `varchar(24)` | 状态机 |
| `current_step` | `varchar(128)` | 当前步骤 |
| `thread_id` | `varchar(128)` | LangGraph 检查点线程 |
| `idempotency_key` | `varchar(200)` unique | 幂等键 |
| `retry_of` | `varchar(36)` | 重试来源 |
| `inputs` / `results` | `text` | JSON |
| `error` | `text` | 失败原因 |
| `requested_by` | `varchar(128)` | 申请人 |
| `created_at` / `updated_at` / `completed_at` | `timestamptz` | 时间 |

### 3.2 `workflow_events`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `varchar(36)` PK | 事件 ID |
| `seq` | `bigint identity` unique | 顺序 |
| `run_id` | `varchar(36)` FK → `workflow_runs.id` | 级联删除 |
| `type` | `varchar(64)` | `run_started` / `approval_required` / `step_succeeded` … |
| `step_id` | `varchar(128)` | 可选步骤 |
| `status` | `varchar(24)` | 可选状态 |
| `data` | `text` | 脱敏 JSON |
| `created_at` | `timestamptz` | 时间 |

事件是 append-only 的运行轨迹，载荷统一脱敏（`password` / `secret` / `token` / `api_key` / `authorization` 等）。

---

## 4. 执行流程

以 `send_email=true` 的周报工作流为例：

1. `POST /api/workflows/weekly_report_flow/runs` 创建 `pending` 运行，写 `run_started`，置 `running`。
2. 图执行 `step_0` 节点：解析输入、取得 Skill，预审批其全部高风险步骤：
   - 写 `pending` 审批行；节点 `interrupt(...)`，图暂停；
   - 运行置 `waiting_approval`，写 `approval_required` / `run_waiting_approval`。
3. 人工在 `/api/approvals/{id}/approve` 通过审批（四眼：申请人不能自批）。
4. `POST /api/workflows/runs/{id}/resume`：
   - 节点重新执行，读取到 `approved`；
   - 若仍有其他 `pending`，返回 `waiting_approval`，条件边自环，再次暂停；
   - 全部通过后 Skill 执行一次，写 `step_started` / `step_succeeded`。
5. 图结束，运行置 `succeeded`，写 `run_succeeded`；`results` 保存每个步骤的 Skill 运行结果。

---

## 5. 代码结构

### 5.1 `src/workflows/models.py`

- `WorkflowStep`：`id`、`skill`、`version`、`inputs`、`when`、`on_error(fail|skip)`。
- `WorkflowDefinition`：`key`、`name`、`version`、`steps`；校验非空、唯一 ID、正版本。
- `WorkflowRegistry`：按 key + version 注册，默认返回最高版本。
- `resolve_references`：递归解析 `{"$input": ...}` / `{"$step": ..., "path": ...}`，缺失即报错。
- `try_resolve_condition`：无法解析的条件返回“未确定”，预审批时按“可能执行”处理。

### 5.2 `src/workflows/runner.py`

- `WorkflowRunner.start/resume/cancel/retry`。
- 每个工作流步骤编译为一个 `step_N` 节点；条件边：
  - `failed/cancelled` → END；
  - `waiting_approval` → 自环回同节点；
  - 否则 → 下一步。
- `_ensure_approvals`：对 Skill 声明的高风险步骤做预审批。
- `_approval_failure`：任一审批被拒绝/过期则步骤失败且不执行。
- `_finalize`：依据 `snapshot.next` 判定 `waiting_approval`，否则按状态 `succeeded/failed`。
- `_interrupted_step`：把待执行节点 `step_N` 映射回业务步骤 ID。

### 5.3 `src/workflows/store.py`

`WorkflowRepository` 协议 + `PostgresWorkflowRepository` / `InMemoryWorkflowRepository`：

- `create_run` 返回 `(record, created)`，幂等键冲突时回读已有运行；
- `list_runs` / `count_runs` 支持状态、工作流、部门过滤；
- `update_run` 只更新允许字段；
- `add_event` / `list_events` 追加与顺序读取。

### 5.4 `src/workflows/saver.py`

`CheckpointerFactory`：

- `memory`：进程级 `MemorySaver`；
- `postgres`：每次操作 `AsyncPostgresSaver.from_conn_string(...)` + `await setup()`；
- 数据库未配置时回退内存并记录 warning。

`AsyncPostgresSaver` 的表由 LangGraph `setup()` 自建，不在 Alembic 链中；`alembic/env.py` 通过 `include_name` 忽略 `checkpoints*`，保证 `alembic check` 干净。

### 5.5 `src/workflows/runtime.py` / `builtin.py`

- 进程级 registry / runner 单例，配置变化时重建；
- 4 个内置单步骤工作流：`weekly_report_flow`、`business_analysis_flow`、`meeting_flow`、`task_followup_flow`。

---

## 6. API

所有端点位于 `/api/workflows`，需要登录（`require_authenticated`）。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/workflows` | `tasks:read` | 工作流定义列表 |
| `GET` | `/api/workflows/runs` | `tasks:read` | 运行列表（状态/工作流过滤） |
| `POST` | `/api/workflows/{key}/runs` | `tasks:read` | 启动运行（支持 `Idempotency-Key`） |
| `GET` | `/api/workflows/runs/{id}` | `tasks:read` | 运行详情 |
| `GET` | `/api/workflows/runs/{id}/events` | `tasks:read` | 运行事件 |
| `POST` | `/api/workflows/runs/{id}/resume` | `tasks:read` | 恢复暂停/运行中的运行 |
| `POST` | `/api/workflows/runs/{id}/cancel` | `tasks:write` | 取消 |
| `POST` | `/api/workflows/runs/{id}/retry` | `tasks:write` | 重试失败的运行 |

错误映射：

- 404：工作流/运行不存在；
- 409：已终态不可恢复、非失败/取消不可重试、缺少检查点；
- 422：定义/输入校验失败；
- 503：工作流中心关闭；
- 403：跨部门访问。

部门隔离复用 `DataScope`：运行写入申请人 `department_id`，列表按部门过滤，详情/恢复/取消/重试做 `allows()` 校验。

---

## 7. 配置

`config/settings.yaml` 新增：

```yaml
workflows:
  enabled: ${WORKFLOWS_ENABLED:-false}
  store: ${WORKFLOWS_STORE:-memory}
  checkpointer: ${WORKFLOWS_CHECKPOINTER:-memory}
  max_steps: ${WORKFLOWS_MAX_STEPS:-50}
  event_limit: ${WORKFLOWS_EVENT_LIMIT:-2000}
```

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `WORKFLOWS_ENABLED` | `false` | 关闭时列表返回空、生命周期端点返回 503 |
| `WORKFLOWS_STORE` | `memory` | `memory` 或 `postgres` |
| `WORKFLOWS_CHECKPOINTER` | `memory` | `memory` 或 `postgres` |
| `WORKFLOWS_MAX_STEPS` | `50` | 单工作流步骤上限 |
| `WORKFLOWS_EVENT_LIMIT` | `2000` | 前端/接口默认事件上限参考 |

默认值不改变既有部署：工作流中心默认关闭，存储与检查点默认内存。

---

## 8. 安全与边界

- **审批前不执行**：预审批阶段只读/写审批队列，不调用任何能力。
- **审批不执行工具**：`/api/approvals/*` 只改队列；执行只发生在 `resume` 同一运行。
- **不重复副作用**：Skill 在全部预审批通过后只运行一次；运行期意外 `approval_required` 直接失败。
- **RBAC 不扩张**：复用 `tasks:read` / `tasks:write`，不新增权限码。
- **部门隔离**：运行、事件、恢复、取消、重试均受 `DataScope` 约束。
- **脱敏**：事件载荷与审批载荷都经过敏感键脱敏。
- **密码不入库不入日志**：数据库密码只从环境变量读取；`build_libpq_dsn` 仅供内部连接，报告与日志使用 `safe_database_url`。

已知边界：

- `WORKFLOWS_CHECKPOINTER=postgres` 使用 psycopg 异步驱动。Windows 的默认 Proactor 事件循环不被 psycopg 支持，部署（或测试）需使用 `WindowsSelectorEventLoopPolicy`；Linux / WSL 不受影响。
- `langgraph-checkpoint-postgres==2.0.25` 与 `langgraph==0.3.34` 组合会打印一条“建议升级 langgraph”的 `DeprecationWarning`。本阶段不升级 LangGraph 核心（避免越界重构），真实 PostgreSQL 跨重启恢复测试已证明该组合可用。
- 事件为拉取式接口；SSE 推送在 4.3 交付。

---

## 9. 改动清单

### 9.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `alembic/versions/0008_workflow_runs.py` | 运行/事件表迁移 |
| `src/workflows/__init__.py` | 包导出 |
| `src/workflows/errors.py` | 工作流错误码 |
| `src/workflows/models.py` | 定义、注册表、引用解析 |
| `src/workflows/store.py` | 运行/事件仓储（PG + 内存） |
| `src/workflows/saver.py` | 检查点工厂 |
| `src/workflows/runner.py` | LangGraph 执行器 |
| `src/workflows/builtin.py` | 4 个内置工作流 |
| `src/workflows/runtime.py` | 进程级单例 |
| `src/api/routes/workflows.py` | `/api/workflows/*` |
| `tests/unit/test_workflows.py` | 13 条工作流单测 |
| `tests/unit/test_workflows_api.py` | 11 条 API 单测 |
| `tests/integration/test_workflow_persistence.py` | 10 条真实 PG 测试 |
| `docs/upgrade/PHASE4_2_REPORT.md` | 本报告 |

### 9.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/db/models.py` | 新增 `WorkflowRunRecord` / `WorkflowEventRecord` |
| `src/db/config.py` | 新增 `build_libpq_dsn`，导出 |
| `src/core/config_loader.py` | 新增 `WorkflowSettings` 并接入 `Settings` |
| `config/settings.yaml` | 新增 `workflows` 配置段 |
| `src/api/main.py` | 挂载工作流路由 |
| `alembic/env.py` | `include_name` 忽略 LangGraph 检查点表 |
| `requirements.txt` / `requirements.lock` / `pyproject.toml` | 新增 `langgraph-checkpoint-postgres==2.0.25` |
| `tests/integration/test_postgres_infra.py` | 迁移头断言改为动态读取 head |
| `README.md` | 新增 Phase 4.2 说明 |

### 9.3 未修改

- Skill 定义、能力实现、审批队列语义。
- 既有 Agent 路由、Task/Report/Audit 仓储与路由。
- 既有 SSE、MCP、RBAC 权限码。
- LangGraph 版本与既有图结构。

---

## 10. 验证结果

### 10.1 静态检查

```powershell
python -m ruff check src tests alembic
```

结果：**All checks passed**。

### 10.2 单元测试

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**861 passed**（Phase 4.1 的 837 + 工作流 13 + API 11）。

覆盖：

- 定义校验、版本注册、引用解析、缺失引用报错；
- 启动即暂停、暂停前零能力调用；
- 审批后恢复只执行一次；
- 拒绝后失败且不执行；
- 两个高风险步骤需分别审批，审批一个后仍暂停，全部通过后各执行一次；
- 无高风险直接执行；
- 幂等键不产生第二次运行；
- 取消、重试、缺检查点恢复报错；
- API 定义列表、启动、详情、事件、恢复、取消、重试、404/409/503/403、部门隔离、`TestClient` 装配。

### 10.3 真实 PostgreSQL

```powershell
$env:POSTGRES_INTEGRATION='1'
$env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'
$env:POSTGRES_USER='eae'
$env:POSTGRES_PASSWORD='<local test password>'
$env:WORKFLOWS_STORE='postgres'
$env:WORKFLOWS_CHECKPOINTER='postgres'
python -m pytest tests/integration/test_postgres_infra.py `
  tests/integration/test_task_report_persistence.py `
  tests/integration/test_approval_persistence.py `
  tests/integration/test_department_isolation.py `
  tests/integration/test_auth_rbac.py `
  tests/integration/test_workflow_persistence.py -q
```

结果：**64 passed**。

新增 10 条覆盖：

- 迁移创建 `workflow_runs` / `workflow_events` 及关键列；
- 二次 `upgrade head` 幂等；
- `build_libpq_dsn` 去掉 `+psycopg`；
- 运行创建 / 查询 / 列表；
- 幂等键命中返回同一运行；
- 运行更新与结果 JSON；
- 状态/工作流/部门过滤与计数；
- 事件追加、顺序、级联删除；
- 运行/事件跨 engine 重启仍在；
- **完整跨重启场景**：进程 1 启动后暂停在 `waiting_approval`，进程 2 使用全新连接恢复 `Command(resume=...)`，审批后成功且只执行一次发送。

### 10.4 迁移一致性

```powershell
python -m alembic check
```

结果：**No new upgrade operations detected.**（LangGraph 自建检查点表已被 `include_name` 排除）。

### 10.5 Skill 回归

```powershell
python -m pytest tests/integration/test_skills_e2e.py `
  tests/integration/test_skills_acceptance.py -q
```

结果：**14 passed**。

### 10.6 已知告警

- `langgraph-checkpoint-postgres` 对 `langgraph==0.3.34` 打印版本建议 `DeprecationWarning`，不影响功能，本阶段不升级 LangGraph。
- Windows 下 psycopg 异步驱动需要 Selector 事件循环；测试模块通过 `event_loop_policy` fixture 隔离设置，生产部署需在入口设置。

---

## 11. 未完成项与后续

- **Phase 4.3**：Task Center / Workflow Designer 前端、SSE 事件推送、运行可视化。
- 用户自定义工作流持久化与编辑（当前仅内置定义）。
- 更细粒度的事件分页/检索 UI。
- 可选：使用同步 `PostgresSaver` 或固定事件循环策略，彻底消除 Windows 异步驱动限制。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备。** Phase 4.2 的暂停/恢复、运行/事件持久化、API 与真实 PostgreSQL 验证均通过；工作区在提交后保持干净。

### 12.2 下一阶段

Phase 4.3：Task Center 与 Workflow Designer 前端、SSE 事件流、运行详情可视化。

### 12.3 停止条件

若出现以下情况应停止并修复：审批前发生能力调用、恢复导致重复副作用、真实 PostgreSQL 无法跨重启恢复、`alembic check` 出现非预期差异、既有单元/集成测试回归。
