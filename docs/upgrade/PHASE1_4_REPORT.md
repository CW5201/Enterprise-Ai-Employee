# Phase 1.4 Audit 工具审计持久化交付报告

- 交付日期：2026-12-08
- 交付范围：工具调用审计账本的 PostgreSQL 持久化、只读审计查询接口、双写与故障回退
- 明确不包含：RBAC / 登录、MinIO、审计防篡改链、审批流、修改 LangGraph 架构
- 基线提交：`02d493f`（`feat: Phase 1.3 Task/Report query enhancements`）
- 工作分支：`main`
- 结论先行：**每次运行产生的权威 `tool_calls` 账本现在可选写入 PostgreSQL（`audit_logs`），默认仍为内存；新增只读 `GET /api/audit` 查询入口，读取优先 PostgreSQL、故障自动回退内存。真实 PostgreSQL 16.16 上已验证建表、升降级、过滤、分页、重启恢复与故障回退。**

---

## 1. 阶段目标与范围

### 1.1 来源

审计方案 Phase 1 的交付项包含：

> Task/Report/Audit 持久化；MinIO 报告对象；重启恢复测试。

Phase 1.2 已完成 Task / Report，Phase 1.3 完成查询增强。Phase 1.4 补齐 **Audit 持久化**。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 数据表 | `audit_logs`（Alembic `0003_tool_audit_persistence`） |
| Repository | `AuditRepository` / `PostgresAuditRepository` |
| 开关 | `AUDIT_STORE_BACKEND`，默认 `memory` |
| 写入 | `POST /api/chat`、`POST /api/chat/stream` 在运行结束后双写审计账本 |
| 读取 | 新增 `GET /api/audit`、`GET /api/audit/{id}`（只读、附加式） |
| 兼容 | 现有 API URL、响应字段、SSE 事件语义不变 |

### 1.3 本阶段明确不做

- 不修改 LangGraph 图结构、节点或 SSE 事件。
- 不引入登录、JWT、RBAC、部门隔离。
- 不引入 MinIO、Redis。
- 不做审计哈希链 / 防篡改证明。
- 不删除或替换现有内存存储。

---

## 2. 审计来源的关键发现

### 2.1 两条工具调用路径

审计前核实发现：

| 路径 | 说明 | 是否记录审计 |
| --- | --- | --- |
| `ToolRegistry.call()`（旧） | `audit_log` 列表，仅覆盖通过该方法的调用 | 仅内存 |
| `MultiToolExecutionNode`（真实执行路径） | 直接调用各工具 `.run()`，把每次调用写入 `state["tool_calls"]` | 权威账本 |

真实运行走的是 `MultiToolExecutionNode`，`ToolRegistry.audit_log` 并不覆盖它。因此 Phase 1.4 **不以 `ToolRegistry.audit_log` 作为持久化来源**，而是持久化每次运行结束后 state 中的 `tool_calls` 账本，避免出现“表有数据但真实调用没被记录”的假实现。

### 2.2 审计字段

`tool_calls` 中每条记录包含：

- `tool`：工具名（sql / rag / kg / analysis …）
- `ok`：是否成功
- `input`：调用输入（已过响应脱敏）
- `error`：失败原因
- `evidence_ref`：证据引用
- `duration_ms`：耗时
- `audit_id`：运行内步骤标识（`{request_id}-step{n}`）

包括 `skipped_upstream_failed` 这类未真正执行的步骤也会入账，符合“每次调用都记录”的契约。

---

## 3. 数据模型与迁移

### 3.1 `audit_logs`

| 列 | 类型 | 说明 |
| --- | --- | --- |
| `id` | `VARCHAR(36)` PK | 审计记录 UUID |
| `seq` | `BIGINT` Identity UNIQUE | 数据库排序键 |
| `request_id` | `VARCHAR(128)` | 来源请求，建索引 |
| `question` | `TEXT` | 来源问题 |
| `tool` | `VARCHAR(64)` | 工具名 |
| `ok` | `BOOLEAN` | 是否成功 |
| `error` | `TEXT` | 失败原因，可空 |
| `evidence_ref` | `VARCHAR(256)` | 证据引用，可空 |
| `duration_ms` | `DOUBLE PRECISION` | 耗时，可空 |
| `audit_id` | `VARCHAR(128)` | 运行内步骤标识，可空 |
| `input` | `TEXT` | 脱敏后的输入 JSON |
| `created_at` | `TIMESTAMPTZ` | 记录时间 |

索引：`ix_audit_logs_request_id`。

### 3.2 Alembic

`alembic/versions/0003_tool_audit_persistence.py`

- `down_revision = "0002_task_report_persistence"`
- `upgrade()` 建表与索引
- `downgrade()` 删索引与表

---

## 4. Repository 设计

### 4.1 接口

```python
class AuditRepository(Protocol):
    def add_many(self, records: list[dict[str, Any]]) -> None: ...
    def get(self, audit_pk: str) -> dict[str, Any] | None: ...
    def list(self, limit=None, offset=0, *, request_id=None, tool=None, ok=None): ...
    def count(self, *, request_id=None, tool=None, ok=None) -> int: ...
    def prune(self, max_rows: int) -> None: ...
```

### 4.2 行为

- `add_many` 按 `id` upsert，重复写入不产生重复行。
- `list` 固定 `ORDER BY seq DESC`，支持 `request_id` / `tool` / `ok` 过滤与 `offset` / `limit`。
- `count` 复用相同过滤条件。
- `prune` 保留最新 N 条，删除更旧记录。
- `input` 以 JSON 文本入库，读取时安全解析为 dict；解析失败回退 `{}`。

### 4.3 工厂

`get_audit_repository()`：

- `memory` → `None`，路由只用内存。
- `postgres` 且数据库已配置 → `PostgresAuditRepository`。
- 非法值或未配置数据库 → 一次性 warning 后回退内存。

---

## 5. 写入与读取策略

### 5.1 写入

`POST /api/chat` 与 `POST /api/chat/stream` 在运行结束后调用：

```python
record_tool_calls(request_id=..., question=..., tool_calls=...)
```

流程：

1. 从 `tool_calls` 构建审计行（UUID、时间、seq）。
2. 写入进程内 `_audit_logs`。
3. 若启用 PostgreSQL，`add_many` + `prune`。
4. 任何持久化异常只记录 warning，不影响已经成功的聊天响应或 SSE 流。

### 5.2 读取

```
启用 postgres：
  尝试 PostgreSQL count + list
    成功 -> 返回数据库结果，写 X-Total-Count
    失败 -> 记录 warning，回退内存
未启用：
  直接读内存
```

### 5.3 脱敏

路由传入的是与 API 响应相同的脱敏投影：

- `POST /api/chat` 复用已脱敏的 `tool_calls`。
- `POST /api/chat/stream` 使用 `strip_raw_content(to_plain(...))`。

因此 `audit_logs.input` 不会包含原始 SQL 行、RAG chunk 正文等业务数据。

---

## 6. 新增查询接口

### 6.1 `GET /api/audit`

可选参数：

| 参数 | 约束 | 说明 |
| --- | --- | --- |
| `limit` | `1..1000` | 不传返回全部匹配项 |
| `offset` | `>= 0` | 默认 0 |
| `request_id` | 精确匹配 | 按请求过滤 |
| `tool` | 精确匹配 | 按工具过滤 |
| `ok` | bool | 按成功/失败过滤 |

响应头：`X-Total-Count`（过滤后、分页前）。

响应体：`AuditOut[]`，按 `seq` 倒序，不含 `input`。

### 6.2 `GET /api/audit/{id}`

返回 `AuditDetail`，在 `AuditOut` 基础上增加脱敏后的 `input`。不存在返回 404。

### 6.3 兼容性

- 两个端点均为新增，不改变任何现有 URL 或响应。
- 默认 `AUDIT_STORE_BACKEND=memory`，未启用时只读进程内账本，不需要数据库。

---

## 7. 改动清单

### 7.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/db/repositories/audit_repository.py` | Audit Repository 协议与 PostgreSQL 实现 |
| `src/api/routes/audit.py` | 内存账本、双写、`GET /api/audit` 查询 |
| `alembic/versions/0003_tool_audit_persistence.py` | `audit_logs` 建表迁移 |
| `tests/unit/test_audit_persistence.py` | 开关、工厂、内存账本、查询接口单测（13 条） |
| `docs/upgrade/PHASE1_4_REPORT.md` | 本报告 |

### 7.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/db/models.py` | 新增 `AuditRecord` |
| `src/db/__init__.py` | 导出 `AuditRecord` |
| `src/db/repositories/__init__.py` | 新增 `get_audit_repository` |
| `src/core/config_loader.py` | `PersistenceSettings.audit_store` |
| `config/settings.yaml` | 新增 `audit_store` |
| `.env.example` | 新增 `AUDIT_STORE_BACKEND` |
| `src/api/main.py` | 注册 audit 路由 |
| `src/api/routes/chat.py` | 运行结束后双写审计 |
| `src/api/routes/chat_stream.py` | 流结束后双写审计 |
| `tests/integration/test_postgres_infra.py` | head 断言更新为 `0003` |
| `tests/integration/test_task_report_persistence.py` | 新增审计 Repository / API 测试，迁移断言扩展 |

### 7.3 未修改

- LangGraph 图结构、节点名、SSE 事件类型与顺序。
- 现有 `/api/tasks`、`/api/reports` 契约。
- 现有内存 `_tasks` / `_reports` / `ToolRegistry.audit_log`。
- 未新增依赖。

---

## 8. 验证结果

### 8.1 单元测试

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**666 passed**（Phase 1.3 基线 653 + Phase 1.4 新增 13），1 条第三方 LangGraph 弃用警告。

新增覆盖：

- `audit_store` 默认 `memory`、环境变量覆盖、值规范化。
- 工厂：memory / 非法值 / 未配置数据库回退 / 已配置返回 PostgreSQL Repository。
- 内存账本：记录、最新优先、`X-Total-Count`、列表不暴露 `input`。
- 过滤：`request_id` / `tool` / `ok`。
- 分页：`limit` / `offset`、越界返回空但保留总数。
- 详情包含 `input`，未知 id 返回 404。
- 空账本、空 `tool_calls` 无副作用。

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

结果：**26 passed**（Phase 1.1 基础设施 9 + Phase 1.2/1.3/1.4 17）。

Phase 1.4 集成覆盖：

1. Audit `add_many` / `list` / `get` / `count` 与全部过滤条件。
2. Audit 分页与排序。
3. `prune` 保留最新 N 条。
4. `audit_logs` 列与 `ix_audit_logs_request_id` 索引。
5. 降级到 `0001` 时删除 `audit_logs`，再升级恢复。
6. 清空内存后通过 `GET /api/audit` 从 PostgreSQL 读取（重启恢复）。
7. 数据库故障时回退内存，不返回 500。

### 8.4 静态检查

```powershell
python -m ruff check src/db src/core/config_loader.py src/api alembic tests/unit/test_audit_persistence.py tests/integration
```

结果：**All checks passed!**

### 8.5 Alembic

```text
python -m alembic current
0003_tool_audit_persistence (head)

python -m alembic check
No new upgrade operations detected.
```

---

## 9. 真实 PostgreSQL 验证细节

### 9.1 环境

| 项 | 值 |
| --- | --- |
| 容器 | `eae-postgres` |
| 镜像 | `postgres:16-alpine` |
| PostgreSQL | `16.16` |
| 主机端口 | `55432` |
| 测试库 | `eae_test` |

### 9.2 迁移实测

```text
--- current ---
0003_tool_audit_persistence (head)

--- downgrade 0001 ---
删除 audit_logs / reports / tasks，保留 system_metadata

--- upgrade head ---
重建 tasks / reports / audit_logs
```

### 9.3 API 重启恢复

1. `AUDIT_STORE_BACKEND=postgres`，记录两条工具调用（sql 成功、rag 失败）。
2. 清空 `_audit_logs` / `_audit_seq`，模拟进程重启。
3. `GET /api/audit?request_id=req-audit` 从 PostgreSQL 返回 2 条，`X-Total-Count=2`。
4. `GET /api/audit?ok=false` 返回 rag 一条。
5. `GET /api/audit/{id}` 返回脱敏 `input`。

### 9.4 故障回退

- 将 `_audit_repository` 替换为始终抛错的实现。
- `list_audit` / `get_audit` 回退内存，返回正确数据，无 500。

---

## 10. 兼容性核对

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 现有 API URL | 未改动 | 通过 |
| 现有响应字段 | 未改动 | 通过 |
| SSE 事件语义 | 43 条冒烟 | 通过 |
| 默认行为 | `AUDIT_STORE_BACKEND=memory` | 通过 |
| Task/Report 契约 | 集成测试 | 通过 |
| Alembic 旧迁移 | `0001` / `0002` 未修改 | 通过 |
| 新增端点 | 仅 `/api/audit*` | 通过 |
| 无关依赖 | 未新增 | 通过 |

---

## 11. 遗留问题与限制

1. **审计接口无鉴权**：`GET /api/audit` 与现有 API 一样没有登录/RBAC；审计数据属于敏感信息，引入 Auth 后必须限制为管理员或审计角色。
2. **输入已脱敏而非原始留存**：为遵守响应脱敏规则，`input` 不保存原始 SQL 行 / RAG 正文；若合规要求“完整原始审计”，需要独立的加密审计存储与访问控制。
3. **无防篡改链**：未实现哈希链、签名或只追加存储；数据库管理员可修改记录。
4. **保留上限 1000 条**：与内存账本一致，超出按 `seq` 淘汰；生产环境应改为按时间/租户分区与归档。
5. **同步双写**：审计写入发生在请求线程内，高并发下会增加响应延迟；后续可改为事件队列。
6. **故障期间不回填**：数据库不可用时审计只写内存，恢复后不会自动补偿（沿用 Phase 1.2 限制）。
7. **偏移分页**：并发写入时 `offset` 分页可能重复/遗漏；需要时改为游标分页。
8. **仅真实执行路径**：`ToolRegistry.audit_log` 的旧路径仍未持久化；当前产品的真实运行不经过它。
9. **无多实例汇总**：各实例内存不同，但启用 PostgreSQL 后读取以数据库为准；未做分布式锁。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入下一阶段的条件。**

理由：

- 审计账本已在真实 PostgreSQL 上完成建表、升降级、写入、过滤、分页、重启恢复与故障回退验证。
- 默认内存模式未改变，现有 API、SSE、单元测试全部通过。
- 审计来源选择真实执行路径的 `tool_calls`，不是假数据。
- Alembic `0003` 与模型一致，`alembic check` 无差异。

### 12.2 下一阶段建议

1. **Docker Compose**：把 PostgreSQL 写入 `docker-compose.yml`，补充本地启动与多实例说明。
2. **持久化补偿 / 对账**：为数据库故障期间的内存记录增加补偿队列或启动对账。
3. **Auth / RBAC**：先确定 Task/Report/Audit 的所有权字段，再引入登录与角色，审计查询限制为管理员/审计角色。
4. **MinIO**：报告附件对象存储，保持 Markdown 正文兼容。
5. **审计归档**：按时间分区、冷热分层与防篡改链。

### 12.3 停止点

按用户指示，本阶段完成后不再等待确认，直接进入下一阶段。
