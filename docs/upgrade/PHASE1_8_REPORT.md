# Phase 1.8 部门数据隔离（Task / Report / Audit）交付报告

- 交付日期：2026-12-09
- 交付范围：Task / Report / Audit 三张业务表的 `department_id` 隔离；读写路径、权限依赖、迁移与测试
- 明确不包含：DuckDB / BI 数据域改造、前端部门上下文、部门管理 API、对象 key 按部门重排、行级策略数据库实现
- 基线提交：`623abec`（`feat: Phase 1.7 report object storage and related improvements`）
- 工作分支：`main`
- 结论先行：**认证用户现在只能读写本部门的 Task / Report / Audit；管理员、超级用户与持有可选 `data:read_all` 权限者可跨部门读取。匿名 / `off` / `optional` 旧行为保持不变。真实 PostgreSQL 已验证迁移、仓储过滤与 API 跨部门 403；全量单测 732 通过、真实 PG 集成 50 通过 + 1 条 MinIO 可选跳过、API/SSE 冒烟 43 通过。**

---

## 1. 阶段目标与范围

### 1.1 来源

审计方案的 Phase 1 交付项：

> 所有业务表带 `department_id`；跨部门访问只能通过显式 `admin` 权限。
> task/report/tool/approval 按 `department_id` 过滤；admin 可跨部门。

Phase 1.2–1.4 完成 Task / Report / Audit 的 PostgreSQL 持久化，1.5 完成 Compose PostgreSQL，1.6 完成 Auth / RBAC，1.7 完成报告对象存储。Phase 1.8 补齐**部门数据隔离**，把认证身份真正落到数据行上。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 迁移 | `tasks` / `reports` / `audit_logs` 增加可空 `department_id` 与索引（Alembic `0006_department_isolation`） |
| 模型 | 三张表新增 `department_id` FK，`ON DELETE SET NULL` |
| 仓储 | Task / Report / Audit Repository 支持 `department_id` + `department_scoped` 过滤与计数 |
| 路由 | 列表静默过滤、详情跨部门返回 403，写入标记调用者部门 |
| 权限 | `POST /api/tasks|chat|chat/stream` 要求 `tasks:write`；列表 / 详情要求 `tasks:read` / `reports:read` / `audit:read` |
| 作用域 | `src/auth/scope.py`：`DataScope`、`can_cross_departments`、`department_for_write` |
| 兼容 | 匿名 / `off` / `optional` 旧调用不套部门过滤，响应结构不变 |
| 测试 | 14 条单测 + 5 条真实 PG 集成 + 既有集成断言更新 |

### 1.3 本阶段明确不做

- 不修改 DuckDB / `GET /api/analytics/*` 的数据口径（现有 DuckDB 表无部门维度，见第 10 章）。
- 不新增部门管理 API、不新增种子权限，避免改变既有 seed 计数。
- 不把对象 key 改为 `reports/{department_id}/...`（保持 Phase 1.7 的 `reports/{report_id}.md`）。
- 不实现数据库行级安全（RLS）或独立策略引擎；隔离在应用层 `DataScope` + Repository 完成。
- 不改变既有 URL、响应字段、SSE 事件语义。

---

## 2. 设计选择

### 2.1 为什么集中到 `DataScope`

部门隔离要在列表、详情、下载、审计四个入口一致生效。若每个路由各写 `if user.department_id != record...`，很容易漏掉某个出口。`src/auth/scope.py` 把判定收敛为一个不可变对象：

- `DataScope.for_user(user)`：匿名或可跨部门 → `isolated=False`；否则 `isolated=True` 且携带本人 `department_id`。
- `DataScope.allows(record)`：未隔离全部放行；隔离时要求 `record.department_id == 本人部门`。
- `can_cross_departments(user)`：`is_superuser`、`admin` 角色、或 `data:read_all` 权限任一成立。
- `department_for_write(user)`：写入时返回调用者部门；匿名返回 `None`。

这样路由只做「取 scope → 查询时传 scope → 详情用 `scope.allows` 校验」，不会各自发明规则。

### 2.2 为什么跨部门读取放行看 `is_superuser` / `admin` / `data:read_all`

- `is_superuser` 是既有 Phase 1.6 的管理员开关，必须继续放行。
- `admin` 角色是审计方案明确写出的跨部门角色。
- `data:read_all` 作为**可选**权限：不写入 seed，若部署方需要给特定审计员跨部门读权限，可自行授予，不会改变默认权限集合与 seed 计数。

### 2.3 未归属记录（`department_id IS NULL`）

Phase 1.2–1.7 写入的历史数据没有部门，匿名调用也会产生 `NULL`。策略是**「无映射即拒绝」**：

- 部门用户**看不到** `department_id IS NULL` 的行；
- 匿名 / legacy 调用者（未隔离）仍能看到全部，包括 `NULL`；
- 管理员可跨部门，也包含 `NULL`。

这是安全默认：无法确定归属的数据不向普通部门用户暴露，同时不破坏旧部署的匿名读取。

### 2.4 为什么详情返回 403 而不是 404

列表跨部门行被静默过滤（不泄露存在性）；但详情 / 下载是按显式 id 访问的：

- 返回 404 会让「不存在」与「存在但无权限」不可区分，排障困难；
- 返回 403 明确表达「记录存在，但属于其他部门」，与既有 RBAC 403 语义一致。

因此详情 / 下载跨部门统一返回 403，列表静默过滤。这是有意的信息暴露取舍，已在第 9 章记录。

### 2.5 写入部门标记：管理员也标本人部门

`department_for_write()` 对**所有**认证用户返回其 `department_id`，包括管理员。跨部门是**读**权限，不应影响记录产生的真实部门；保留写入部门便于后续按产生地统计与审计。

---

## 3. 数据模型与迁移

### 3.1 三张表新增列

| 表 | 列 | 类型 | 可空 | 外键 | 索引 |
| --- | --- | --- | --- | --- | --- |
| `tasks` | `department_id` | `VARCHAR(36)` | 是 | `departments.id`，`ON DELETE SET NULL` | `ix_tasks_department_id` |
| `reports` | `department_id` | `VARCHAR(36)` | 是 | `departments.id`，`ON DELETE SET NULL` | `ix_reports_department_id` |
| `audit_logs` | `department_id` | `VARCHAR(36)` | 是 | `departments.id`，`ON DELETE SET NULL` | `ix_audit_logs_department_id` |

- 可空：兼容 Phase 1.2–1.7 历史行与匿名写入。
- `ON DELETE SET NULL`：删除部门不级联删除业务历史，只把归属置空（随后对部门用户隐藏）。
- 索引：列表按部门过滤是高频路径。

### 3.2 Alembic

`alembic/versions/0006_department_isolation.py`

- `down_revision = "0005_report_object_storage"`
- `upgrade()`：依次为三张表加列 + 建索引
- `downgrade()`：反序删索引 + 删列

真实 PostgreSQL 上已验证：

```text
python -m alembic current
0006_department_isolation (head)

python -m alembic check
No new upgrade operations detected.
```

集成测试还覆盖了 `0006 → 0005 → 0006` 的降级 / 再升级。

---

## 4. 权限与依赖

### 4.1 路由与权限

| 方法 | 路径 | 权限依赖 | 作用域行为 |
| --- | --- | --- | --- |
| POST | `/api/tasks` | `tasks:write` | 写入标记调用者部门 |
| GET | `/api/tasks` | `tasks:read` | 按 scope 过滤 + `X-Total-Count` |
| GET | `/api/tasks/{id}` | `tasks:read` | 跨部门 403 |
| POST | `/api/chat` | `tasks:write` | Task / Audit 记录标记部门 |
| POST | `/api/chat/stream` | `tasks:write` | SSE 运行结束时 Task / Report / Audit 标记部门 |
| GET | `/api/reports` | `reports:read` | 按 scope 过滤 |
| GET | `/api/reports/{id}` | `reports:read` | 跨部门 403 |
| GET | `/api/reports/{id}/download` | `reports:read` | 跨部门 403 |
| GET | `/api/audit` | `audit:read` | 按 scope 过滤 |
| GET | `/api/audit/{id}` | `audit:read` | 跨部门 403 |

### 4.2 与 Phase 1.6 RBAC 的关系

- `require_permission(...)` 在 `off` / `optional` 模式下对匿名请求放行，保持旧 API 可用。
- 一旦请求携带有效 token，权限检查与部门隔离同时生效。
- 内置 `auditor` 角色可读 `audit:read`；普通 `employee` 无 `audit:read`，因此在审计列表上先被角色检查拦下（403），早于部门过滤。

### 4.3 兼容性：保留两参数 `chat` 调用

部分单测与集成用 `lambda request, body: ...` 直接 monkeypatch `chat`。`create_task` 因此对匿名调用保持两参数调用，认证调用才额外传 `user=`：

```python
if user is None:
    result = _run_chat(request, ChatRequest(...))
else:
    result = _run_chat(request, ChatRequest(...), user=user)
```

同理，路由函数签名使用 `user: CurrentUser = None`，直接函数调用（绕过 FastAPI 默认值）仍可工作。

---

## 5. 读写路径

### 5.1 Task

- 写入：`create_task` / `record_task` 用 `department_for_write(user)` 标记 `department_id`；`chat()` 记录完成态时也带同一部门。
- 列表：优先 `PostgresTaskRepository.count/list(department_id=..., department_scoped=...)`；数据库不可用时回退内存，内存侧用 `scope.allows` 过滤。
- 详情：仓储 / 内存取回后 `scope.allows(record)`，否则 403。

### 5.2 Report

- 写入：`record_run_report(..., department_id=...)`，聊天与 SSE 均传入；上传对象存储与写 PostgreSQL 都会携带该列。
- 列表：仓储 `department_scoped` 过滤；响应字段不含 `department_id`、`object_key`，结构不变。
- 详情 / 下载：先按 id 取记录，再 `DataScope.allows` 校验，跨部门 403。

### 5.3 Audit

- 写入：`record_tool_calls(..., department_id=...)` 写入每条工具调用记录。
- 列表：仓储 `department_scoped` 过滤；内存回退同样用 `scope.allows`。
- 详情：跨部门 403。

### 5.4 SSE

`chat_stream` 在生成器开始时解析一次 `department_id`，运行结束持久化 Task / Report / Audit 时复用，避免在长流中重复取用户。

---

## 6. 匿名 / 旧行为兼容

| 场景 | 行为 |
| --- | --- |
| `EAE_AUTH_MODE=off`，匿名请求 | `DataScope.isolated=False`，不加部门过滤，行为与 Phase 1.7 一致 |
| `EAE_AUTH_MODE=optional`，匿名请求 | 同上 |
| `optional` / `required`，认证普通用户 | 只读本部门；历史 `NULL` 行不可见 |
| 管理员 / 超级用户 / `data:read_all` | 跨部门可读，写入仍标记本人部门 |
| 未配置 PostgreSQL | 内存存储按 scope 过滤，接口不 500 |
| 旧报告 / 旧任务 | `department_id=NULL`，对匿名与管理员可见，对部门用户隐藏 |

响应模型、URL、SSE 事件名与字段均未改动；`department_id` 不出现在对外响应中。

---

## 7. 改动清单

### 7.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/auth/scope.py` | `DataScope`、`can_cross_departments`、`department_for_write` |
| `alembic/versions/0006_department_isolation.py` | 三表 `department_id` 列与索引迁移 |
| `tests/unit/test_department_isolation.py` | 14 条 hermetic 单测（内存后端 + API 依赖注入） |
| `tests/integration/test_department_isolation.py` | 5 条真实 PostgreSQL 测试 |
| `docs/upgrade/PHASE1_8_REPORT.md` | 本报告 |

### 7.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/db/models.py` | 三张业务表新增 `department_id` FK |
| `src/db/repositories/task_repository.py` | `department_id` / `department_scoped` 过滤与计数 |
| `src/db/repositories/report_repository.py` | 同上 |
| `src/db/repositories/audit_repository.py` | 同上 |
| `src/api/routes/tasks.py` | 写入标记部门、列表 / 详情隔离、`tasks:*` 权限、两参数兼容 |
| `src/api/routes/reports.py` | 列表 / 详情 / 下载隔离与 `reports:read` |
| `src/api/routes/audit.py` | 列表 / 详情隔离与 `audit:read` |
| `src/api/routes/chat.py` | `tasks:write`、Task / Audit 写入部门 |
| `src/api/routes/chat_stream.py` | `tasks:write`、SSE 结束写入部门 |
| `tests/integration/test_postgres_infra.py` | head 断言改为 `0006_department_isolation` |
| `tests/integration/test_task_report_persistence.py` | 三表列断言与部门索引断言 |
| `README.md` | Phase 1.8 说明、Phase 1.6 备注更新 |

### 7.3 未修改

- 所有对外 URL、响应模型、下载文件名、SSE 事件。
- DuckDB / Milvus / Neo4j / LLM 配置与 LangGraph 核心流程。
- Phase 1.1–1.7 的迁移文件（`0001`–`0005` 未改）。
- 既有测试（只更新必要的列 / head 断言，未删除）。

---

## 8. 验证结果

### 8.1 静态检查

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m ruff check src tests alembic
```

结果：**All checks passed!**

### 8.2 单元测试

```powershell
python -m pytest tests/unit -q
```

结果：**732 passed**（Phase 1.7 基线 718 + Phase 1.8 新增 14），1 条第三方 LangGraph 弃用警告。

Phase 1.8 新增 14 条覆盖：

- `DataScope`：匿名不隔离、认证隔离、admin / superuser / `data:read_all` 跨部门、写入部门。
- Task：列表 / 详情隔离、历史 `NULL` 行对部门用户隐藏、对匿名可见、管理员可见全部。
- Report：列表 / 详情 / 下载隔离，匿名旧行为不变。
- Audit：列表 / 详情隔离。
- API 装配：认证用户列表过滤 + 详情 403、缺权限 403、管理员看全部、`POST /api/tasks` 写入部门。

### 8.3 真实 PostgreSQL 集成

```powershell
$env:POSTGRES_INTEGRATION='1'
$env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'
$env:POSTGRES_USER='eae'
$env:POSTGRES_PASSWORD='<本地测试密码>'
python -m pytest tests/integration/test_postgres_infra.py tests/integration/test_task_report_persistence.py tests/integration/test_auth_rbac.py tests/integration/test_report_objects.py tests/integration/test_department_isolation.py -q
```

结果：**50 passed, 1 skipped**。

- Phase 1.1–1.7 基线 45 条全部通过（`test_task_report_persistence.py` 的列 / 索引断言已更新为包含 `department_id`）。
- Phase 1.8 新增 5 条通过：
  1. 三表存在 `department_id` 与索引；降级到 `0005` 删除该列，再升级恢复。
  2. Task 仓储按部门过滤 / 计数；`department_scoped=True` 且 `department_id=None` 只匹配 `NULL` 行；无 scope 返回全部。
  3. Report / Audit 仓储同样按部门过滤 / 计数。
  4. 真实登录后：Alice 只看到本部门 Task / Report、跨部门详情 / 下载 403；employee 无 `audit:read` 被拒；auditor 只看到本部门审计、跨部门审计 403；admin 看到全部并可访问其他部门。
  5. `POST /api/tasks` 在 PostgreSQL 中落库的 `department_id` 等于调用者部门。
- 1 条 skipped：live MinIO 测试需要 `MINIO_INTEGRATION=1` 与可达 MinIO（Phase 1.7 遗留环境限制，不影响本阶段）。

### 8.4 API / SSE 冒烟

```powershell
python -m pytest tests/unit/test_phase6_api_routes.py tests/unit/test_phase6_sse.py tests/unit/test_phase6_stream_evidence.py -q
```

结果：**43 passed**。

### 8.5 Alembic

```text
python -m alembic current
0006_department_isolation (head)

python -m alembic check
No new upgrade operations detected.
```

### 8.6 真实 PostgreSQL 环境

```text
docker ps --filter name=eae-postgres
eae-postgres  Up ... (healthy)
```

使用真实 PostgreSQL 16（`postgres:16-alpine`，端口 `55432`），数据库名以 `_test` 结尾；集成测试拒绝非 `_test` 库。

---

## 9. 安全与边界

### 9.1 安全要点

- 隔离在应用层统一由 `DataScope` 判定，列表 / 详情 / 下载 / 审计四个出口一致。
- 默认拒绝无法映射归属的数据（`NULL` 行对部门用户隐藏）。
- 跨部门读取必须显式具备 `is_superuser` / `admin` / `data:read_all`，不靠隐式放行。
- 写入部门来自已认证用户上下文，不接受请求体指定，避免伪造归属。
- 列表静默过滤不泄露他部门存在性；详情 403 只在已知 id 时触发。
- 权限依赖在 `off` / `optional` 下对匿名放行，符合旧部署兼容要求。

### 9.2 已知信息暴露取舍

详情 / 下载返回 403 会告诉调用者「该 id 存在但属于其他部门」。这是为了排障可读性；若部署方更在意存在性隐藏，可改为 404（只需调整路由分支），但当前按审计方案与 RBAC 语义选择 403。

### 9.3 限制

1. **DuckDB / BI 未隔离**：现有 DuckDB 表无部门维度，`/api/analytics/*` 仍按角色级数据域（见第 10 章）。
2. **无数据库 RLS**：隔离依赖应用层；直接连库的旁路查询不受约束。
3. **无部门管理 API**：部门仍通过 seed / `ensure_department` 创建。
4. **对象 key 不含部门**：`reports/{report_id}.md` 未按部门分目录；对象访问仍经 API 的 `DataScope` 校验。
5. **`NULL` 行不可迁移归属**：历史匿名数据不会自动分配部门，需要后续离线回填才能对部门用户可见。
6. **无跨部门写**：管理员写入仍标记本人部门，暂不支持代其他部门写入。

---

## 10. 开放决策：DuckDB 数据域

审计方案把「部门数据隔离难（DuckDB 现有表无部门维度）」列为高风险项，并提出两种口径：

- 按「部门 → 允许的数据域 / 表」映射；
- 先只用角色级数据域。

本阶段选择**先保持角色级数据域**，原因：

- 现有 DuckDB 业务表没有部门列，强行加谓词需要数据重构与映射表，超出 Phase 1.8 范围；
- Task / Report / Audit 是审计与历史数据，隔离收益最直接、风险最低；
- 先交付可验证的业务表隔离，把 BI 口径作为独立决策留给后续阶段。

后续若要做部门级 BI，需要：

1. 明确 DuckDB 表 / 视图与部门的映射；
2. 在 `sql_execution` / `sql_tool` 注入部门谓词或按部门视图；
3. 无映射时**拒绝而非放行**（与本章原则一致）。

---

## 11. 兼容性核对

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 匿名 / `off` / `optional` 旧读取 | 单测 + 既有 API 冒烟 | 通过 |
| 报告 URL / 字段 / 下载 | 43 条 API/SSE 冒烟 | 通过 |
| Task / Audit / Auth 契约 | 既有单测 + 真实 PG 集成 | 通过 |
| 两参数 `chat` monkeypatch | `test_phase6_api_routes.py` 等 | 通过 |
| Alembic `0001`–`0005` | 未修改；`0006` 降级 / 升级 | 通过 |
| 响应不含 `department_id` | 路由 `_summary` / `_to_out` 排除 | 通过 |
| 既有测试未删除 | `git status` / 全量运行 | 通过 |
| 新增依赖 | 无（仅复用 SQLAlchemy / FastAPI） | 通过 |

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入下一阶段的条件。**

理由：

- 迁移在真实 PostgreSQL 上升级 / 降级 / `alembic check` 全部通过，head 为 `0006_department_isolation`。
- 732 条单测、50 条真实 PG 集成、43 条 API/SSE 冒烟全部通过；无删除既有测试。
- 部门隔离覆盖 Task / Report / Audit 的列表、详情、下载与写入路径，管理员跨部门与匿名兼容均已验证。
- 未改变既有 URL、响应结构、SSE 语义；无新增运行时依赖。
- 唯一未覆盖项是 DuckDB / BI 部门维度，已作为显式开放决策记录，不阻塞 Phase 1 其余交付。

### 12.2 下一阶段建议

1. **DuckDB 部门数据域**：确定映射表 / 视图与无映射拒绝策略，补齐 `/api/analytics/*` 隔离。
2. **历史数据回填**：为 `department_id IS NULL` 的 Task / Report / Audit 提供离线归属工具。
3. **部门管理 API**：`/api/admin/departments` 增删改查，配合前端部门上下文。
4. **前端登录与部门上下文**：`/login`、token 存储、401 刷新、部门切换展示。
5. **数据库层加固**（可选）：评估 PostgreSQL RLS，作为应用层隔离的纵深防御。

### 12.3 停止点

按用户指示，本阶段完成后不再等待确认，直接进入下一阶段。
