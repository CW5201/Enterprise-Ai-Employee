# Phase 1.2 Task / Report 持久化交付报告

- 交付日期：2026-12-07
- 交付范围：Repository 抽象、Task / Report PostgreSQL 持久化、双写与故障回退、Alembic `0002` 迁移
- 明确不包含：MinIO、Redis、RBAC、审批、MCP、Skill、Workflow、真实用户体系
- 基线提交：`6e8025f`（`feat: Phase 1.1 PostgreSQL infrastructure`）
- 工作分支：`main`
- 结论先行：**Task / Report 已具备可选的 PostgreSQL 持久化能力：默认仍为内存模式，启用后写入双写、读取 PostgreSQL 优先、数据库故障时自动回退内存。真实 PostgreSQL 16.16 上已完成建表、升降级、Repository CRUD、排序、淘汰、API 契约、故障回退与跨进程恢复验证。**

---

## 1. 当前 Task / Report 架构审计

### 1.1 审计前现状

| 项 | 审计结果 |
| --- | --- |
| Task 存储 | `src/api/routes/tasks.py` 进程内 `_tasks: dict`，上限 200，重启丢失 |
| Report 存储 | `src/api/routes/reports.py` 进程内 `_reports: dict`，上限 200，重启丢失 |
| 排序 | 进程内自增 `seq`，列表按 `seq` 倒序 |
| Task 写入点 | `POST /api/tasks`、`POST /api/chat/stream`（通过 `record_task`） |
| Report 写入点 | `POST /api/chat`、`POST /api/chat/stream`（通过 `record_run_report`） |
| API 契约 | `TaskOut`、`ReportOut`、`ReportDetail`，字段与路径已稳定 |
| 数据库 | Phase 1.1 已建立 PostgreSQL 连接、Session、Alembic 基线与 `/health` |
| 业务表 | 无；只有技术表 `system_metadata` |

### 1.2 审计结论

- 现有路由的读写逻辑集中在两个模块，适合通过 Repository 做可选持久化，不需要改动 API 层契约。
- 现有测试直接访问 `_tasks` / `_reports`，因此**不能删除或替换内存存储**，只能在其旁边增加持久化镜像。
- 默认行为必须保持内存模式，否则会让现有部署和测试强依赖数据库。

---

## 2. PostgreSQL 持久化设计

### 2.1 设计原则

1. **默认零变化**：`TASK_STORE_BACKEND` / `REPORT_STORE_BACKEND` 默认 `memory`，现有行为完全不变。
2. **双写**：启用后，内存存储继续写入；同时把同一条记录 upsert 到 PostgreSQL。
3. **读优先数据库**：启用后，列表与详情优先从 PostgreSQL 读取，因此重启后仍可恢复历史。
4. **故障回退**：数据库不可用时，写失败只记录日志、读失败回退内存，不把成功的聊天请求变成 500。
5. **保留上限**：沿用 200 条保留上限，按数据库 `seq` 淘汰最旧记录。
6. **契约不变**：Repository 输出与内存记录同形（`dict`），API 响应模型无需修改。

### 2.2 表设计

#### `tasks`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `VARCHAR(36)` PK | 对外任务 UUID |
| `seq` | `BIGINT` Identity UNIQUE | 数据库生成排序键 |
| `question` | `TEXT` | 任务问题 |
| `status` | `VARCHAR(64)` | `running` / `completed` / `failed` / `clarification` |
| `route` | `VARCHAR(64)` | 路由结果 |
| `answer` | `TEXT` | 答案 |
| `created_at` | `TIMESTAMPTZ` | 创建时间 |
| `completed_at` | `TIMESTAMPTZ` | 完成时间，可空 |
| `latency_ms` | `DOUBLE PRECISION` | 总延迟，可空 |

#### `reports`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `VARCHAR(36)` PK | 报告 UUID |
| `seq` | `BIGINT` Identity UNIQUE | 数据库生成排序键 |
| `title` | `VARCHAR(80)` | 列表标题 |
| `question` | `TEXT` | 来源问题 |
| `request_id` | `VARCHAR(128)` | 来源请求，建索引 |
| `created_at` | `TIMESTAMPTZ` | 创建时间 |
| `format` | `VARCHAR(16)` | 默认 `markdown` |
| `markdown` | `TEXT` | 报告正文 |
| `content_chars` | `INTEGER` | 正文字符数 |
| `evidence_count` | `INTEGER` | 证据数 |
| `supported_claims` | `INTEGER` | 支持声明数 |
| `unsupported_claims` | `INTEGER` | 未支持声明数 |
| `conflicts` | `INTEGER` | 冲突数 |

### 2.3 时间与排序

- 对外时间格式保持 `YYYY-MM-DDTHH:MM:SSZ`。
- 入库时解析为 UTC `TIMESTAMPTZ`，出库时格式化为同样的字符串。
- `seq` 由 PostgreSQL Identity 生成，保证同一秒内多次写入仍可稳定排序。
- 更新同一条记录（例如 `running → completed`）不会改变其 `seq`。

---

## 3. Repository 抽象

### 3.1 目录

```
src/db/repositories/__init__.py
src/db/repositories/task_repository.py
src/db/repositories/report_repository.py
```

### 3.2 接口

`TaskRepository` / `ReportRepository` 使用 `Protocol` 定义：

| 方法 | 作用 |
| --- | --- |
| `upsert(record)` | 按 `id` 插入或更新 |
| `get(id)` | 读取单条 |
| `list(limit)` | 按 `seq` 倒序读取 |
| `prune(max_rows)` | 保留最新 N 条，删除更旧记录 |

### 3.3 工厂

`get_task_repository()` / `get_report_repository()`：

- 后端为 `memory` → 返回 `None`，路由只使用内存。
- 后端为 `postgres` 且数据库已配置 → 返回 PostgreSQL Repository。
- 后端值非法 → 记录一次警告并回退内存。
- 后端为 `postgres` 但数据库未配置 → 记录一次警告并回退内存。

### 3.4 路由集成

- `record_task` / `create_task` / `record_run_report`：写完内存后调用镜像函数。
- `list_tasks` / `get_task` / `list_reports` / `_get`：优先 Repository，异常时回退内存。
- 镜像异常只写日志，不影响 HTTP 响应。

---

## 4. 数据模型与 Alembic 迁移

### 4.1 新增模型

- `src/db/models.py` 新增 `TaskRecord`、`ReportRecord`
- 两者均继承 Phase 1.1 的统一 `Base`，沿用约束命名规范

### 4.2 新 revision

`alembic/versions/0002_task_report_persistence.py`

- `upgrade()`：创建 `tasks`、`reports` 及 `ix_reports_request_id`
- `downgrade()`：删除索引与两张表
- `down_revision = "0001_initial_infrastructure"`

### 4.3 迁移验证

```powershell
python -m alembic current
python -m alembic upgrade head
python -m alembic downgrade 0001_initial_infrastructure
python -m alembic upgrade head
python -m alembic check
```

真实执行结果见第 9 节。

---

## 5. 配置与开关

### 5.1 新增配置

`config/settings.yaml`：

```yaml
persistence:
  task_store: ${TASK_STORE_BACKEND:-memory}
  report_store: ${REPORT_STORE_BACKEND:-memory}
```

`.env.example`：

```dotenv
TASK_STORE_BACKEND=memory
REPORT_STORE_BACKEND=memory
```

### 5.2 可选值

| 值 | 行为 |
| --- | --- |
| `memory` | 仅使用进程内字典（默认） |
| `postgres` | 双写 PostgreSQL，读取优先数据库，失败回退内存 |

### 5.3 与 Phase 1.1 配置的关系

- `postgres` 模式要求 `POSTGRES_ENABLED=true` 或 `DATABASE_URL` 已配置。
- 复用 Phase 1.1 的连接池、超时、密码掩码与健康检查。
- 未配置数据库时不会启动失败，只回退内存并记录警告。

---

## 6. 读写策略与故障回退

### 6.1 写入

```
路由写入内存 -> 立即返回
             -> 异步性同步 upsert PostgreSQL（同一请求内）
             -> prune 保留最新 200 条
```

- PostgreSQL 写入失败：记录 warning，内存记录仍然有效。
- 重复写入同一 `id`：执行更新，不产生重复行。

### 6.2 读取

```
启用 postgres：
  尝试 PostgreSQL
    成功 -> 返回数据库结果（重启后仍可见）
    失败 -> 记录 warning，回退内存
未启用：
  直接读取内存
```

### 6.3 降级行为

- 数据库宕机不会导致 `/api/tasks`、`/api/reports` 返回 500。
- 故障期间新产生的记录只存在于内存，数据库恢复后**不会自动回填**（见遗留问题）。
- `/health` 仍会如实报告 PostgreSQL `offline`，不会把故障描述为正常。

---

## 7. 新增与修改文件

### 7.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/db/repositories/__init__.py` | Repository 工厂与导出 |
| `src/db/repositories/task_repository.py` | Task Repository、时间转换 |
| `src/db/repositories/report_repository.py` | Report Repository |
| `alembic/versions/0002_task_report_persistence.py` | Task / Report 建表迁移 |
| `tests/unit/test_persistence_config.py` | 开关、工厂、时间工具单测（9 条） |
| `tests/integration/test_task_report_persistence.py` | 真实 PostgreSQL 持久化测试（10 条） |
| `docs/upgrade/PHASE1_2_REPORT.md` | 本报告 |

### 7.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/core/config_loader.py` | 新增 `PersistenceSettings`、`Settings.persistence` |
| `src/db/models.py` | 新增 `TaskRecord`、`ReportRecord` |
| `src/db/__init__.py` | 导出新模型 |
| `src/api/routes/tasks.py` | 双写镜像、数据库优先读取、内存回退 |
| `src/api/routes/reports.py` | 双写镜像、数据库优先读取、内存回退 |
| `config/settings.yaml` | 新增 `persistence` 段 |
| `.env.example` | 新增 `TASK_STORE_BACKEND` / `REPORT_STORE_BACKEND` |
| `tests/integration/test_postgres_infra.py` | head revision 断言更新为 `0002` |

### 7.3 未修改

- API URL、请求体、响应字段、SSE 事件语义未改动。
- 内存存储 `_tasks` / `_reports` 保留，现有测试无需重写。
- 未引入 MinIO、Redis、RBAC、审批、MCP、Skill、Workflow。

---

## 8. 测试结果

### 8.1 单元测试

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**644 passed**（Phase 1.1 基线 635 + Phase 1.2 新增 9），1 条第三方 LangGraph 弃用警告。

新增覆盖：

- 默认 `memory`
- 环境变量覆盖两个开关
- 值大小写与空白规范化
- 非法后端回退内存
- `postgres` 但数据库未配置时回退
- 数据库已配置时返回 PostgreSQL Repository
- 时间字符串解析 / 格式化 / naive UTC 处理

### 8.2 API / SSE 冒烟

```powershell
python -m pytest tests/unit/test_phase6_api_routes.py tests/unit/test_phase6_sse.py tests/unit/test_phase6_stream_evidence.py -q
```

结果：**43 passed**。

### 8.3 真实 PostgreSQL 集成

```powershell
$env:POSTGRES_INTEGRATION='1'
$env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'
$env:POSTGRES_USER='eae'
$env:POSTGRES_PASSWORD='<本地测试密码>'
python -m pytest tests/integration/test_postgres_infra.py tests/integration/test_task_report_persistence.py -q
```

结果：**19 passed**（Phase 1.1 基础设施 9 条 + Phase 1.2 持久化 10 条）。

Phase 1.2 覆盖：

1. Task upsert / get / 排序
2. Task 更新不重复、不改变 `seq`
3. Task 淘汰保留最新 N 条
4. Report upsert / get / 排序
5. Report 淘汰保留最新 N 条
6. `tasks` / `reports` 表与列、`request_id` 索引
7. `downgrade 0001` 删除两张表并保留 `system_metadata`
8. 再 `upgrade head` 恢复
9. `alembic check` 模型与 schema 一致
10. 清空内存后通过 API 读取 PostgreSQL，验证重启恢复；数据库故障时回退内存

### 8.4 静态检查

```powershell
python -m ruff check src/db src/core/config_loader.py src/api/routes/tasks.py src/api/routes/reports.py alembic tests/unit/test_persistence_config.py tests/integration/test_task_report_persistence.py tests/integration/test_postgres_infra.py
```

结果：**All checks passed!**

---

## 9. 真实 PostgreSQL 验证

### 9.1 环境

| 项 | 值 |
| --- | --- |
| 容器 | `eae-postgres` |
| 镜像 | `postgres:16-alpine` |
| PostgreSQL | `16.16` |
| 主机端口 | `55432` |
| 测试库 | `eae_test` |

### 9.2 Alembic 实测

```text
--- current ---
0002_task_report_persistence (head)

--- downgrade 0001 ---
Running downgrade 0002_task_report_persistence -> 0001_initial_infrastructure

--- tables after downgrade ---
alembic_version
system_metadata

--- upgrade head ---
Running upgrade 0001_initial_infrastructure -> 0002_task_report_persistence

--- tables after upgrade ---
alembic_version
reports
system_metadata
tasks

--- check ---
No new upgrade operations detected.
```

### 9.3 跨进程持久化实测

进程 1 写入 Task / Report，进程 2（全新 Python 进程）读取：

```text
--- process 1: write ---
written

--- process 2: read ---
task {'id': 'manual-restart-proof', 'seq': 1, 'question': '跨进程持久化',
      'status': 'completed', 'route': 'sql', 'answer': 'ok',
      'created_at': '2026-12-07T09:00:00Z',
      'completed_at': '2026-12-07T09:00:01Z', 'latency_ms': 1.0}
report manual-report-proof # proof
cross-process persistence OK
```

该验证证明数据确实写入了 PostgreSQL，而不是依赖进程内状态。

### 9.4 API 重启恢复实测

集成测试 `test_tasks_and_reports_survive_memory_clear`：

1. 通过 `record_task` / `record_run_report` 写入。
2. 清空 `_tasks` / `_reports`，模拟进程重启。
3. `GET /api/tasks`、`GET /api/tasks/{id}`、`GET /api/reports`、`GET /api/reports/{id}`、`GET /api/reports/{id}/download` 均从 PostgreSQL 返回正确数据。
4. 响应字段与旧契约一致。

### 9.5 故障回退实测

集成测试 `test_database_failure_falls_back_to_memory`：

- 将 Repository 替换为始终抛错的实现。
- `list_tasks` / `get_task` / `list_reports` / `_get` 均回退内存并返回数据。
- 没有 500，没有异常泄漏到 HTTP 层。

---

## 10. 兼容性验证

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 默认行为 | 开关默认 `memory` | 通过 |
| 现有单测 | `tests/unit` | 644 passed |
| API / SSE | Phase 6 路由与 SSE 测试 | 43 passed |
| Task 响应契约 | `TaskOut` 字段未变 | 通过 |
| Report 响应契约 | `ReportOut` / `ReportDetail` 未变 | 通过 |
| 现有内存存储 | `_tasks` / `_reports` 保留 | 通过 |
| Alembic 1.1 基线 | `0001` 未修改，`0002` 向后兼容 | 通过 |
| Phase 1.1 集成测试 | 9 条全部通过 | 通过 |
| LangGraph / 图结构 | 未修改 | 未触碰 |
| 无关依赖 | 未新增 | 通过 |

---

## 11. 遗留问题

1. **故障期间不自动回填**：数据库宕机时新记录只写入内存，恢复后不会自动同步到 PostgreSQL。后续可增加补偿队列或启动时对账。
2. **无 MinIO**：Report 的 Markdown 正文直接存 PostgreSQL；大附件对象存储留到后续阶段。
3. **无分页**：沿用 200 条上限与全量列表，未新增分页参数，避免改变现有契约。
4. **无多实例协调**：双写以单进程内存为第一落点；多实例部署时各实例内存不同，但读取以 PostgreSQL 为准，基本可用；未做分布式锁或事件总线。
5. **无鉴权 / 部门隔离**：本阶段不涉及 RBAC，所有任务与报告对现有 API 可见。
6. **写入是同步的**：在请求线程内完成 PostgreSQL upsert，未引入后台任务队列；高并发下会增加请求延迟。
7. **`seq` 由数据库生成**：内存 `seq` 与数据库 `seq` 不保证一致；读取以当前后端为准，不影响对外字段。
8. **Docker 容器为本地临时实例**：未写入 `docker-compose.yml`，重启 Docker Desktop 后需要重新启动容器。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入下一阶段的条件。**

理由：

- Task / Report 已在真实 PostgreSQL 上完成持久化、恢复、排序、淘汰与故障回退验证。
- 默认内存模式未改变，现有 API、SSE 和测试全部通过。
- Repository 抽象已建立，后续可在其上增加分页、审计、部门隔离或 MinIO。
- Alembic `0002` 可升级、可回退，`alembic check` 无差异。
- 全量单测、集成测试、API/SSE 冒烟、Ruff 全部通过。

### 12.2 下一阶段建议

1. 增加 Task / Report 分页与过滤参数（保持默认行为不变）。
2. 增加故障期间的持久化补偿 / 对账机制。
3. 将 PostgreSQL 写入 Compose，并补充多实例部署说明。
4. 如需报告附件，再引入 MinIO，并保持 Markdown 正文兼容。
5. 在引入 RBAC 前，先确定任务与报告的所有权字段。

### 12.3 停止点

本阶段到此停止，等待确认后再进入下一阶段。
