# Phase 4.1 持久化人工审批队列交付报告

- 交付日期：2026-12-10
- 交付范围：`skill_approvals` 表与迁移、仓储、`QueueApprovalGate`、`/api/approvals/*`、审批中心前端、单测与真实 PostgreSQL 测试
- 明确不包含：LangGraph `interrupt()` / `Command(resume=...)`、自动暂停/恢复、Workflow 定义与 Designer、Task Center 事件流
- 基线提交：`1567997`（`feat: Phase 3.4 skill approval surfacing acceptance and docs`）
- 工作分支：`main`
- 结论先行：**Phase 3 的“只阻断”升级为“持久化排队 + 人工决策 + 恢复执行”。高风险步骤首次到达时写入 `pending` 且不执行；审批通过后，只有恢复同一 `run_id` 的运行才会执行该步骤；真实 PostgreSQL 下审批记录跨进程重启仍可查询。队列默认内存模式，不改变既有部署行为。**

---

## 1. 阶段目标与范围

### 1.1 来源

`docs/upgrade/AUDIT_AND_PLAN.md` Phase 4 要求：

> 审批队列、通过/拒绝、过期、四眼原则；高风险工具执行前强制阻断。
> 验收：审批前工具绝不执行；审批后恢复执行。

Phase 3.1–3.4 已交付声明式 Skill 与默认阻断门。4.1 先把“阻断”变成真正可用的人工审批队列，为 4.2 的 LangGraph 暂停/恢复与 4.3 的 Workflow 打底座。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 数据库 | `skill_approvals` 表 + Alembic `0007_skill_approvals` |
| 模型 | `SkillApprovalRecord` |
| 仓储 | `ApprovalRepository` 协议、PostgreSQL 实现、内存实现 |
| 服务 | `ApprovalQueue`：排队、查询、决策、过期、四眼 |
| 审批门 | `QueueApprovalGate`，运行时默认注入 |
| API | 列表、详情、通过、拒绝、过期扫描 |
| 前端 | 「审批中心」页面与侧边栏入口 |
| 测试 | 后端单测 14 条、真实 PostgreSQL 8 条、前端 1 条 |

### 1.3 本阶段明确不做

- 不实现 LangGraph 检查点与自动恢复（4.2）。
- 不实现 Workflow 定义、状态机、重试/取消（4.2–4.3）。
- 不新增 RBAC 权限码（复用 `tasks:read` / `tasks:write`）。
- 不改变既有 API URL、响应结构、SSE、LangGraph、MCP。

---

## 2. 设计选择

### 2.1 审批与执行分离

审批接口只修改队列行，不执行任何能力。真正执行发生在“恢复同一 `run_id`”的运行中：

1. 首次运行：高风险步骤 → 写 `pending` → 返回 `approval_required`，能力调用次数为 0；
2. 审批：`pending → approved/rejected`；
3. 恢复：同一 `run_id` 再次运行，审批门看到 `approved` 才放行该步骤。

这样“谁批准”和“何时执行”分别可审计，也避免审批接口变成任意代码执行入口。

### 2.2 默认内存、可切 PostgreSQL

`skills.approval_store` 默认 `memory`：与 Phase 3 一样无需任何新基础设施，但队列已可决策/过期。设置 `postgres` 且 `database.configured` 时使用持久化实现；数据库不可用时记录警告并回退内存，符合既有 `persistence.*` 的选择逻辑。

### 2.3 幂等键 `(run_id, step_id)`

同一运行的同一步骤只会有一行审批。数据库唯一约束 + 仓储冲突回读，保证并发请求也不会产生两份审批。重复提交审批不会覆盖第一次决策。

### 2.4 四眼与过期

- 四眼：`requested_by` 存在时，`decided_by` 不得相同；匿名请求不适用。
- 过期：`expires_at` 之后 `pending` 被标记 `expired`；过期后再决策返回冲突。
- 列表/详情/过期扫描都会惰性触发过期清理。

---

## 3. 数据库设计

迁移：`alembic/versions/0007_skill_approvals.py`，`down_revision = 0006_department_isolation`。

```text
skill_approvals
  id                 varchar(36)  pk
  seq                bigint       identity, unique   -- 排序键
  department_id      varchar(36)  null, fk departments(id) ON DELETE SET NULL
  run_id             varchar(128) not null, index
  skill              varchar(128) not null
  version            varchar(32)  not null default ''
  step_id            varchar(128) not null
  capability         varchar(64)  not null
  risk_level         varchar(16)  not null default 'high'
  status             varchar(16)  not null default 'pending', index
  requested_by       varchar(128) null
  reason             text         not null default ''
  payload            text         not null default '{}'  -- 脱敏 JSON
  decided_by         varchar(128) null
  decided_at         timestamptz  null
  comment            text         not null default ''
  expires_at         timestamptz  null
  created_at         timestamptz  not null
  unique(run_id, step_id)
```

设计说明：

- 与 `tasks` / `reports` / `audit_logs` 一致：UUID 字符串主键 + `seq` 排序 + 可空 `department_id`。
- `payload` 使用文本 JSON，与 `audit_logs.input` 的脱敏存储方式一致，避免引入两套序列化。
- `unique(run_id, step_id)` 是幂等键，防止同一步骤重复排队。

---

## 4. 仓储层

`src/db/repositories/approval_repository.py`

| 方法 | 作用 |
| --- | --- |
| `create` | 写入一条审批；同 `(run_id, step_id)` 冲突时回读已有行 |
| `get` | 按审批 ID 查询 |
| `find_run_step` | 按运行 + 步骤查询（审批门使用） |
| `list` / `count` | 状态、运行、技能、部门过滤 |
| `decide` | 原子决策；仅 `pending` 行会被更新；行锁 `FOR UPDATE` |
| `expire_due` | 批量标记过期 `pending` |
| `prune` | 只裁剪已决策行，`pending` 永不裁剪 |

两种实现共享同一 protocol：

- `PostgresApprovalRepository`：SQLAlchemy + `Database.session_scope`；
- `InMemoryApprovalRepository`：线程安全字典，默认部署与单测使用。

---

## 5. 审批服务与审批门

`src/skills/approval_queue.py`

### 5.1 `ApprovalQueue`

- `request(...)`：构造脱敏载荷、计算过期时间、幂等写入；
- `lookup(run_id, step_id)`：审批门查询；
- `decide(...)`：四眼校验 → 过期校验 → 原子更新；
- `list/count`：先惰性过期再查询；
- `expire_due()`：扫描过期。

错误类型：

| 异常 | 含义 | API |
| --- | --- | --- |
| `ApprovalNotFoundError` | 审批不存在 | 404 |
| `ApprovalConflictError` | 已决策 / 违反四眼 | 409 |
| `ApprovalExpiredError` | 决策前已过期 | 409 |

### 5.2 `QueueApprovalGate`

```text
check(request):
  record = lookup(run_id, step_id)
  if record is None:
      record = request(...)          # 写 pending
  if record.status == approved:
      return approved              # 仅对同一 run_id / step_id 放行
  if record.status == pending:
      if expired: expire_due(); -> denied
      return denied("waiting for approval")
  return denied("approval rejected/expired")
```

运行时 `build_default_engine()` 默认注入 `QueueApprovalGate(get_approval_queue())`。`SkillEngine.run()` 新增可选 `run_id` 参数，用于恢复同一运行；不传时行为与 Phase 3 完全一致。

### 5.3 载荷脱敏

`password / secret / token / api_key / authorization` 等字段在入库前替换为 `***`。审批人能看到“要做什么”，看不到凭据。

---

## 6. API

`src/api/routes/approvals.py`

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/approvals` | `tasks:read` | 列表，支持 `status` / `run_id` / `skill` / 分页 |
| GET | `/api/approvals/{id}` | `tasks:read` | 详情（部门隔离） |
| POST | `/api/approvals/{id}/approve` | `tasks:write` | 通过，可带 `comment` |
| POST | `/api/approvals/{id}/reject` | `tasks:write` | 拒绝，可带 `comment` |
| POST | `/api/approvals/expire` | `tasks:write` | 手动触发过期扫描 |

响应模型 `ApprovalOut` 包含审批 ID、运行、技能、步骤、能力、风险、状态、申请人、部门、原因、脱敏载荷、审批人、时间、意见、过期标记。

部门隔离复用 `DataScope`：非管理员只能看到 / 决策本部门审批；跨部门详情返回 403。

---

## 7. 前端审批中心

`src/frontend/Vue3/src/views/approvals/ApprovalsView.vue`

- 侧边栏新增「审批中心」（`/approvals`，图标 `Checked`）；
- 状态筛选：全部 / 待审批 / 已通过 / 已拒绝 / 已过期；
- 表格：创建时间、技能、步骤、风险、状态、申请人、审批人、过期时间、操作；
- 展开行：审批 ID、运行 ID、技能版本、步骤/能力、原因、意见、脱敏载荷；
- 待审批行提供「通过 / 拒绝」，弹窗填写意见；
- 决策成功后原地更新行，无需整页刷新；
- 空状态与加载失败均有明确提示。

`src/frontend/Vue3/src/api/approvals.ts` 提供 `listApprovals` / `getApproval` / `approveApproval` / `rejectApproval` 与纯函数 `isDecidable`。

---

## 8. 配置

`config/settings.yaml` 的 `skills` 段新增：

```yaml
skills:
  approval_store: ${SKILLS_APPROVAL_STORE:-memory}
  approval_expiry_seconds: ${SKILLS_APPROVAL_EXPIRY_SECONDS:-86400}
  four_eyes: ${SKILLS_FOUR_EYES:-true}
```

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SKILLS_APPROVAL_STORE` | `memory` | `memory` 或 `postgres` |
| `SKILLS_APPROVAL_EXPIRY_SECONDS` | `86400` | 0 表示不过期 |
| `SKILLS_FOUR_EYES` | `true` | 申请人不得自批 |

默认值不改变既有部署：Skills 仍默认关闭，审批队列默认内存。

---

## 9. 改动清单

### 9.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `alembic/versions/0007_skill_approvals.py` | 审批队列表迁移 |
| `src/db/repositories/approval_repository.py` | 仓储协议 + PG / 内存实现 |
| `src/skills/approval_queue.py` | 队列服务 + `QueueApprovalGate` |
| `src/api/routes/approvals.py` | `/api/approvals/*` |
| `tests/unit/test_approvals.py` | 14 条单测 |
| `tests/integration/test_approval_persistence.py` | 8 条真实 PG 测试 |
| `src/frontend/Vue3/src/api/approvals.ts` | 前端 API |
| `src/frontend/Vue3/src/api/approvals.test.ts` | 1 条前端单测 |
| `src/frontend/Vue3/src/views/approvals/ApprovalsView.vue` | 审批中心页面 |
| `docs/upgrade/PHASE4_1_REPORT.md` | 本报告 |

### 9.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/db/models.py` | 新增 `SkillApprovalRecord` |
| `src/core/config_loader.py` | `SkillSettings` 新增审批配置 |
| `config/settings.yaml` | 新增审批配置项 |
| `src/skills/runtime.py` | 默认注入 `QueueApprovalGate`；重置时清理队列缓存 |
| `src/skills/engine.py` | `run()` 支持可选 `run_id` |
| `src/skills/__init__.py` | 导出队列与审批错误 |
| `src/skills/approval.py` | 更新模块说明 |
| `src/api/main.py` | 挂载审批路由 |
| `src/frontend/Vue3/src/types/index.ts` | 新增审批类型 |
| `src/frontend/Vue3/src/router/index.ts` | 新增 `/approvals` |
| `src/frontend/Vue3/src/components/Sidebar.vue` | 新增审批中心入口 |
| `tests/integration/test_postgres_infra.py` | 迁移头断言更新为 `0007_skill_approvals` |
| `README.md` | 新增 Phase 4.1 说明 |

### 9.3 未修改

- 既有 Skill 定义、能力实现、执行语义（除可选 `run_id`）。
- Task / Report / Audit 仓储与路由。
- LangGraph 节点、SSE 事件、MCP、RBAC 权限码。
- 既有测试逻辑（仅迁移头断言随新迁移更新）。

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

结果：**837 passed**（Phase 3.4 的 823 + 本阶段 14）。

覆盖：

- 排队幂等、载荷脱敏、列表过滤、部门过滤；
- 通过 / 拒绝、已决策冲突、四眼自批冲突、四眼关闭；
- 过期扫描与过期后决策冲突；
- 审批门首次阻断、审批后同 `run_id` 恢复执行、拒绝后保持阻断；
- 一个运行中两个高风险步骤分别排队；
- API 列表 / 详情 / 通过 / 拒绝、404 / 409 / 403；
- `TestClient` 应用装配。

### 10.3 真实 PostgreSQL

```powershell
$env:POSTGRES_INTEGRATION='1'
$env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'
$env:POSTGRES_USER='eae'
$env:POSTGRES_PASSWORD='<local test password>'
python -m pytest tests/integration/test_postgres_infra.py `
  tests/integration/test_auth_rbac.py `
  tests/integration/test_department_isolation.py `
  tests/integration/test_report_objects.py `
  tests/integration/test_task_report_persistence.py `
  tests/integration/test_approval_persistence.py -q
```

结果：**58 passed, 1 skipped**（跳过项为 live MinIO，`MINIO_INTEGRATION=1` 才运行）。

新增 8 条覆盖：

- 迁移创建 `skill_approvals` 及关键列；
- 二次 `upgrade head` 幂等；
- 创建 / 查询 / `find_run_step`；
- 同 `(run_id, step_id)` 幂等；
- 状态 / 运行 / 部门过滤；
- 决策原子性（二次决策不覆盖）；
- 批量过期；
- 释放引擎后重新连接，审批记录仍存在（重启恢复）。

### 10.4 迁移一致性

```powershell
python -m alembic check
```

结果：**No new upgrade operations detected.**

### 10.5 Skill 回归

```powershell
python -m pytest tests/integration/test_skills_e2e.py `
  tests/integration/test_skills_acceptance.py -q
```

结果：**14 passed**（真实 DuckDB + 本地 HTTP / SMTP）。

### 10.6 前端

```powershell
$env:PATH="F:\Learningsoftware\node\versions\24.11.1;$env:PATH"
npm run test        # 28 passed（7 个测试文件）
npm run type-check  # 通过
npm run build       # 通过
```

### 10.7 运行时冒烟

在真实应用装配（非补丁引擎）下：

```text
POST /api/skills/weekly_report/run  {"send_email": true}
-> 200 approval_required（notify 步骤）
GET  /api/approvals                 -> 200，1 条 pending
POST /api/approvals/{id}/approve    -> 200 approved
```

---

## 11. 安全与边界

### 11.1 安全要点

- 高风险步骤在审批前 **绝不执行**；单测与被阻断的端到端都断言写入能力零调用。
- 审批接口不执行工具，只改队列状态；执行与审批分离。
- 四眼原则默认开启，申请人不能自批。
- 载荷去敏后入库，凭据不进入审批记录。
- 数据库密码只来自环境变量，不写入仓库。
- 队列默认内存；启用 Postgres 需显式配置，升级不新增执行面。
- 审批门异常仍 fail closed（沿用 Phase 3 语义）。

### 11.2 已知边界（4.2 / 4.3 处理）

1. 恢复运行目前由调用方显式传入相同 `run_id`；尚无 LangGraph `interrupt()` / `Command(resume=...)` 自动恢复。
2. 恢复会重新执行前置低风险步骤（如 SQL 查询）；4.2 用检查点避免重复计算。
3. 一个技能有多个高风险步骤时，需要逐个审批；4.2 支持连续恢复。
4. 尚无 Workflow 定义、Task Center 事件流与 Workflow Designer。
5. 部门隔离仅作用于审批可见性；跨部门审批委派/角色分配留待 4.3。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入 Phase 4.2 的条件。**

理由：

- `skill_approvals` 迁移、模型、仓储、队列、审批门、API、前端全部落地；
- 真实 PostgreSQL 下审批跨重启持久化，迁移 `up/down` 与 `alembic check` 通过；
- “审批前不执行、审批后恢复执行、拒绝后保持阻断”有可执行断言；
- 全量单测 837、真实 PG 58+1 skip、Skill E2E 14、前端 28 全部通过；
- 对既有 API/SSE/LangGraph/MCP 零行为变更。

### 12.2 下一阶段

Phase 4.2：把显式 `run_id` 恢复升级为 LangGraph `AsyncPostgresSaver` + `interrupt()` / `Command(resume=...)`，实现自动暂停/恢复/取消/重试，并将运行状态与事件持久化。

### 12.3 停止点

按用户指示，本阶段完成后不等待确认，直接进入 Phase 4.2。
