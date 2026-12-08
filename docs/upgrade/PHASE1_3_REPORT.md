# Phase 1.3 Task / Report 查询增强交付报告

- 交付日期：2026-12-08
- 交付范围：Task / Report 列表的可选分页与过滤、`X-Total-Count` 响应头
- 明确不包含：新增数据库表、Alembic 迁移变更、SSE 语义变更、响应字段变更、RBAC、MinIO、审计持久化
- 基线提交：`6e409f8`（`feat: Phase 1.2 Task/Report persistence`）
- 工作分支：`main`
- 结论先行：**在不改变默认响应与现有契约的前提下，`GET /api/tasks`、`GET /api/reports` 已支持可选分页与过滤；内存模式与 PostgreSQL 模式行为一致；真实 PostgreSQL 16.16 上已验证过滤、分页、计数与 API 契约。**

---

## 1. 阶段目标与范围

### 1.1 来源

Phase 1.2 报告第 12.2 节的下一步建议第一条：

> 增加 Task / Report 分页与过滤参数（保持默认行为不变）。

Phase 1.3 未收到独立规格，因此按该建议收敛为**最小、可回退的查询增强**，不扩展其他能力。

### 1.2 本阶段交付

| 端点 | 新增可选参数 | 行为 |
| --- | --- | --- |
| `GET /api/tasks` | `limit`、`offset`、`status`、`route` | 过滤 + 分页，仍按最新优先 |
| `GET /api/reports` | `limit`、`offset`、`request_id` | 过滤 + 分页，仍按最新优先 |

两个端点均新增响应头 `X-Total-Count`，表示**过滤后、分页前**的匹配总数。

### 1.3 本阶段明确不做

- 不新增数据库表，不修改 `0002` 迁移，不新增 Alembic revision。
- 不修改 SSE 事件类型、顺序或负载。
- 不新增或删除现有响应字段。
- 不新增自由文本搜索、排序方向参数、游标分页。
- 不涉及 RBAC、部门隔离、审计持久化、MinIO。

---

## 2. 默认行为兼容性

### 2.1 不传任何参数

- `GET /api/tasks` 返回与 Phase 1.2 完全一致的全量最新优先列表。
- `GET /api/reports` 返回与 Phase 1.2 完全一致的全量最新优先列表。

唯一可见差异是新增了 `X-Total-Count` 响应头；响应体、字段、顺序均未变化。

### 2.2 现有测试兼容

- 现有单测直接访问 `_tasks` / `_reports` 的设计保留。
- 现有 Phase 1.2 集成测试中直接调用路由函数的用例已最小化调整：调用 `list_tasks` / `list_reports` 时显式传入 `Response` 与已解析的查询默认值（`limit=None, offset=0, ...`）。这是测试调用方式适配，不改变生产行为，也未删除任何断言。

---

## 3. 参数语义与校验

### 3.1 Task 查询参数

| 参数 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `limit` | int，可空 | `1 <= limit <= 200` | 不传返回全部匹配项 |
| `offset` | int | `>= 0` | 默认 0 |
| `status` | str，可空 | 精确匹配 | 例如 `completed`、`failed` |
| `route` | str，可空 | 精确匹配 | 例如 `sql`、`rag` |

### 3.2 Report 查询参数

| 参数 | 类型 | 约束 | 说明 |
| --- | --- | --- | --- |
| `limit` | int，可空 | `1 <= limit <= 200` | 不传返回全部匹配项 |
| `offset` | int | `>= 0` | 默认 0 |
| `request_id` | str，可空 | 精确匹配 | 报告来源请求 |

### 3.3 非法值

- `limit=0`、`limit>200`、`offset<0` 由 FastAPI 校验返回 **422**。
- `limit` 上限复用 `MAX_TASKS` / `MAX_REPORTS`（均为 200），与保留策略一致。

---

## 4. 内存模式实现

### 4.1 Task

1. 读取 `_tasks`，按 `seq` 倒序。
2. 若传 `status`，保留 `status` 相等的记录。
3. 若传 `route`，保留 `route` 相等的记录。
4. 写入 `X-Total-Count = len(过滤后列表)`。
5. 应用 `items[offset:]`，若 `limit` 非空再截断 `[:limit]`。

### 4.2 Report

1. 读取 `_reports`，按 `seq` 倒序。
2. 若传 `request_id`，保留相等记录。
3. 写入 `X-Total-Count`。
4. 应用 `offset` / `limit`，再经 `_summary` 投影为 `ReportOut`。

### 4.3 关键点

- **过滤发生在分页之前**，因此 `X-Total-Count` 与过滤条件一致。
- 列表响应仍不含 `markdown` 正文；详情与下载不受影响。
- 偏移超过末尾时返回空列表，但 `X-Total-Count` 仍为过滤后的总数。

---

## 5. PostgreSQL 模式实现

### 5.1 Repository 接口扩展

`TaskRepository` / `ReportRepository` 的 `list` 方法签名扩展为：

```python
def list(
    self,
    limit: int | None = 200,
    offset: int = 0,
    *,
    status: str | None = None,   # Task
    route: str | None = None,    # Task
    request_id: str | None = None,  # Report
) -> list[dict[str, Any]]: ...

def count(
    self,
    *,
    status: str | None = None,     # Task
    route: str | None = None,      # Task
    request_id: str | None = None, # Report
) -> int: ...
```

### 5.2 SQL 行为

- 过滤条件以 `WHERE` 注入。
- 排序固定 `ORDER BY seq DESC`。
- `OFFSET` 仅在非零时追加。
- `LIMIT` 仅在非 `None` 时追加，保持默认全量。
- `count()` 使用 `SELECT count(*)` 并复用相同过滤条件。

### 5.3 路由读取顺序

1. 优先调用 Repository 的 `count()` 与 `list()`。
2. 成功时写入 `X-Total-Count` 并返回数据库结果。
3. 任一步异常时记录 warning，回退内存路径，仍写入 `X-Total-Count`。
4. 数据库故障不会导致 500。

---

## 6. 代码改动清单

### 6.1 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/api/routes/tasks.py` | 新增查询参数、`X-Total-Count`、内存与 PostgreSQL 双路径过滤/分页 |
| `src/api/routes/reports.py` | 新增查询参数、`X-Total-Count`、内存与 PostgreSQL 双路径过滤/分页 |
| `src/db/repositories/task_repository.py` | `list(limit, offset, status, route)` 与 `count(...)` |
| `src/db/repositories/report_repository.py` | `list(limit, offset, request_id)` 与 `count(...)` |
| `tests/integration/test_task_report_persistence.py` | 新增 Repository 查询测试、PostgreSQL API 查询测试；适配直接调用路由函数的旧用例 |

### 6.2 新增文件

| 文件 | 作用 |
| --- | --- |
| `tests/unit/test_task_report_query.py` | 内存模式查询参数单测（9 条） |
| `docs/upgrade/PHASE1_3_REPORT.md` | 本报告 |

### 6.3 未修改

- `alembic/`：无新 revision，`0002` 为 head。
- `src/db/models.py`：无新表或新列。
- SSE 路由与事件：未触碰。
- `TaskOut` / `ReportOut` / `ReportDetail`：字段未变。

---

## 7. 测试设计

### 7.1 新增单测（内存模式）

`tests/unit/test_task_report_query.py`：

1. 默认无参数返回全量最新优先，`X-Total-Count` 正确。
2. `limit` + `offset` 分页正确。
3. `status` / `route` 单条件与组合过滤。
4. `offset` 超出末尾返回空列表但保留总数。
5. 非法 `limit` / `offset` 返回 422（参数化 3 例）。
6. Report 默认列表与 `request_id` 过滤。
7. Report 分页不改变列表投影（不返回 `markdown`），详情仍包含正文。

### 7.2 新增集成测试（真实 PostgreSQL）

在 `tests/integration/test_task_report_persistence.py` 增加：

- `TestRepositoryQuery::test_task_filters_pagination_and_count`
  - `count()` 无过滤 / 按 `status` / 按 `route` / 组合过滤。
  - `list()` 排序、分页、过滤。
- `TestRepositoryQuery::test_report_filter_pagination_and_count`
  - `request_id` 过滤、计数、分页。
- `TestApiQueryWithPostgres::test_query_parameters_read_from_postgres`
  - 清空内存后，通过 API 带查询参数从 PostgreSQL 读取。
  - 验证 `X-Total-Count` 与过滤结果。

### 7.3 保留的测试

- `TestApiRestartRecovery::test_tasks_and_reports_survive_memory_clear`
- `TestApiRestartRecovery::test_database_failure_falls_back_to_memory`

后者已适配新签名，仍验证数据库故障时回退内存、不返回 500。

---

## 8. 验证结果

### 8.1 单元测试

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**653 passed**（Phase 1.2 基线 644 + Phase 1.3 新增 9），1 条第三方 LangGraph 弃用警告。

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

结果：**22 passed**（Phase 1.1 基础设施 9 条 + Phase 1.2/1.3 持久化与查询 13 条）。

### 8.4 静态检查

```powershell
python -m ruff check src/api/routes/tasks.py src/api/routes/reports.py src/db/repositories tests/unit/test_task_report_query.py tests/integration/test_task_report_persistence.py
```

结果：**All checks passed!**

### 8.5 Alembic

```text
python -m alembic current
0002_task_report_persistence (head)

python -m alembic check
No new upgrade operations detected.
```

本阶段未新增迁移；模型与 schema 保持一致。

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

### 9.2 Repository 层验证

- 写入 3 条 Task，其中 2 条 `completed`、1 条 `failed`，1 条 `route=rag`。
- `count()` 分别为 3 / 2 / 2 / 1，与过滤条件一致。
- `list()` 默认返回 `t3, t2, t1`；`limit=1, offset=1` 返回 `t2`；`status=completed` 返回 `t3, t1`；`route=rag` 返回 `t3`。
- Report 同理验证 `request_id` 过滤与分页。

### 9.3 API 层验证

- 通过 `TASK_STORE_BACKEND=postgres` / `REPORT_STORE_BACKEND=postgres` 启用持久化。
- 写入 Task / Report 后清空 `_tasks` / `_reports`，模拟进程重启。
- 带 `status=completed&limit=1` 请求 `/api/tasks`，返回正确记录且 `X-Total-Count=1`。
- 无参数请求 `/api/tasks`，`X-Total-Count=2` 且返回 2 条。
- 带 `request_id` 请求 `/api/reports`，`X-Total-Count=1`，`request_id` 正确。

### 9.4 故障回退验证

- 将 Repository 替换为始终抛错的实现。
- 内存路径仍返回正确过滤/分页结果。
- 无异常泄漏到 HTTP 层，无 500。

---

## 10. 兼容性核对

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 默认响应体 | 不传参数对比旧行为 | 通过 |
| 默认排序 | `seq` 倒序 | 通过 |
| 现有响应字段 | `TaskOut` / `ReportOut` / `ReportDetail` 未变 | 通过 |
| SSE | Phase 6 SSE 测试 | 43 passed |
| 内存存储 | `_tasks` / `_reports` 保留 | 通过 |
| PostgreSQL 模式 | 集成测试 | 22 passed |
| 故障回退 | 集成测试 | 通过 |
| Alembic | `0002` head，`alembic check` 无差异 | 通过 |
| 现有测试 | 未删除，仅适配直接调用签名 | 通过 |
| 无关依赖 | 未新增 | 通过 |

---

## 11. 遗留问题与限制

1. **偏移分页在并发写入下不稳定**：`offset` 分页在列表头部新增记录时可能重复或遗漏；如需严格一致性，需要游标分页（本阶段不做）。
2. **`count` 与 `list` 是两条 SQL**：二者不在同一事务快照中，极端并发下总数与当前页可能短暂不一致。
3. **过滤为精确匹配**：`status` / `route` / `request_id` 区分大小写，不支持模糊搜索或多值过滤。
4. **`limit` 上限固定 200**：与内存保留上限一致；未提供更大的导出式分页。
5. **Report 列表不返回正文**：分页只影响元数据列表，正文仍通过详情/下载获取。
6. **无排序方向参数**：始终最新优先。
7. **内存模式先过滤后分页**：全量列表仍在进程内排序，数据量受 200 条上限约束。
8. **无新增索引**：现有 `ix_reports_request_id` 覆盖报告过滤；Task 的 `status` / `route` 过滤在 200 条量级下无需额外索引，数据量增长后需评估。
9. **持久化补偿未实现**：数据库故障期间的新记录只存在内存，恢复后不会自动回填（沿用 Phase 1.2 限制）。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入下一阶段的条件。**

理由：

- 查询增强在内存与真实 PostgreSQL 两种后端下行为一致。
- 默认响应与现有契约未改变，全量单测、API/SSE 冒烟、集成测试全部通过。
- 未新增迁移，Alembic 一致性检查通过。
- 静态检查通过，改动范围可控、可回退。

### 12.2 下一阶段建议

1. 若数据量增长，评估为 Task `status` / `route` 增加索引，或引入游标分页。
2. 增加故障期间的持久化补偿 / 对账机制。
3. 将 PostgreSQL 写入 Docker Compose，并补充多实例部署说明。
4. 在引入 RBAC 前，先确定任务与报告的所有权字段。
5. 如需报告附件，再引入 MinIO，并保持 Markdown 正文兼容。

### 12.3 停止点

本阶段到此停止，等待确认后再进入下一阶段。
