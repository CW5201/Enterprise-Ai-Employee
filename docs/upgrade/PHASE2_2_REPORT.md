# Phase 2.2 内置 MCP 服务器（filesystem + database）交付报告

- 交付日期：2026-12-09
- 交付范围：只读沙箱文件系统 MCP Server、只读 DuckDB 数据库 MCP Server、真实 stdio 端到端测试
- 明确不包含：task management / email / calendar 适配器、文件写入、数据库写入、HTTP 传输实服验收、前端 Tool Center
- 基线提交：`1577300`（`feat: Phase 2.1 MCP tool center foundation`）
- 工作分支：`main`
- 结论先行：**新增两个可直接注册的参考 MCP Server：`filesystem`（沙箱只读）与 `database`（DuckDB 只读）。二者复用 Phase 2.1 的注册 / 治理 / 审计，并通过真实 stdio 子进程完成发现、调用、越界拒绝与写语句拒绝验证。全量单测 754 通过、真实 PG 集成 50 通过 + 1 条 MinIO 可选跳过、MCP 集成 4 通过、API/SSE 冒烟 43 通过。**

---

## 1. 阶段目标与范围

### 1.1 来源

审计方案 Phase 2 要求：

> 优先接入：database（只读 SQL）、filesystem（沙箱）、task management（内部 Task API）。
> email/calendar 适配器：配置存在才可用；未配置明确 `unavailable`，不伪造发送成功。

Phase 2.1 已交付工具中心的注册 / 发现 / 治理 / 熔断 / 审计。2.2 交付**最先落地的两个只读适配器**：filesystem 与 database。它们既能直接使用，也作为后续 Server 的参考实现。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| filesystem Server | `src/mcp/servers/filesystem.py`，沙箱只读 |
| filesystem 工具 | `list_files` / `read_text` / `stat` / `sandbox_info` |
| database Server | `src/mcp/servers/database.py`，DuckDB 只读 |
| database 工具 | `list_tables` / `query` |
| 安全 | 路径穿越拒绝、符号链接解析、SQL 守卫、只读连接、缺失文件明确失败 |
| 测试 | 3 条 helper 单测 + 3 条真实 stdio 集成（filesystem×2、database×1） |
| 文档 | 配置示例与 README |

### 1.3 本阶段明确不做

- 不接入 task management / email / calendar（Phase 2.3）。
- 不提供文件写入 / 删除工具。
- 不提供数据库写入通道。
- 不启动真实 HTTP MCP 服务（Phase 2.1 已实现 HTTP 传输）。
- 不做前端 Tool Center 页面（Phase 2.4）。

---

## 2. 设计选择

### 2.1 为什么用独立 FastMCP 进程而不是在 API 内注册函数

MCP 的工程价值在于「工具与宿主解耦」：Server 可有独立依赖、独立发布、独立权限。若把工具写进 API 进程，就退化成普通函数调用，无法验证真实的 MCP 握手、Schema 与错误语义。因此两个适配器都是独立的 `python -m src.mcp.servers.<name>` stdio 进程，由 Phase 2.1 的 `SDKToolBackend` 以标准 MCP 协议驱动。

### 2.2 为什么本阶段只读

- filesystem 写入与 database 写入是高风险副作用，审计方案要求经审批（Phase 4）。
- 只读适配器可以先验证协议、治理与审计闭环，风险最低。
- 保留扩展点：后续可增加 `write_text` / `execute` 工具并标记 `risk_level: high`，走审批。

### 2.3 为什么复用 `SQLExecutor`

`src/core/sql_executor.py` 已经实现：

- 单语句校验；
- `SELECT` / `WITH` 白名单；
- 关键字与文件函数黑名单；
- 真实超时 `Connection.interrupt()`；
- 行数上限；
- 只读连接且文件缺失时拒绝创建空库。

database Server 直接复用，避免出现「MCP 通道绕过了原有 SQL 安全」的漏洞。

### 2.4 为什么用环境变量选择沙箱根 / 数据库

Server 是独立进程，不应把宿主路径硬编码进代码，也不应通过 MCP 参数让调用者指定任意根目录（否则等于没有沙箱）。因此：

- `EAE_MCP_FS_ROOT` 决定 filesystem 根；
- `EAE_MCP_DUCKDB_PATH` 决定 database 文件；
- 工具参数只能是**相对沙箱根**的路径或 SQL。

---

## 3. filesystem Server

`src/mcp/servers/filesystem.py`

### 3.1 工具

| 工具 | 参数 | 行为 |
| --- | --- | --- |
| `sandbox_info` | — | 返回沙箱根与是否存在 |
| `list_files` | `path="."`, `recursive=false` | 列目录；目录以 `/` 结尾；只返回相对路径 |
| `read_text` | `path`, `max_bytes=65536` | 读取 UTF-8 文本；超过上限报错 |
| `stat` | `path` | 返回类型与大小（相对路径） |

### 3.2 路径安全

`_resolve(relative)`：

1. `root = EAE_MCP_FS_ROOT`（默认 `data/mcp_sandbox`），`resolve()` 归一；
2. `candidate = (root / relative).resolve()`；
3. 要求 `candidate == root` 或 `root` 是 `candidate` 的父目录，否则 `ValueError`。

要点：

- 绝对路径会覆盖 `root / path` 的拼接结果，随后被父目录检查拒绝；
- `..` 穿越被 `resolve()` 折叠后拒绝；
- 符号链接被 `resolve()` 跟随，指向根外的链接同样被拒绝；
- 响应只返回相对路径，不泄露宿主绝对路径（`sandbox_info` 除外，用于本地运维）。

---

## 4. database Server

`src/mcp/servers/database.py`

### 4.1 工具

| 工具 | 参数 | 行为 |
| --- | --- | --- |
| `list_tables` | — | 列出 DuckDB 用户表 |
| `query` | `sql`, `max_rows=200` | 执行单条只读查询，返回列 / 行 / 截断标记 / 耗时 |

### 4.2 安全

- 复用 `SQLExecutor(read_only=True)` 与 `guard_sql`；
- 只允许单条 `SELECT` / `WITH`；
- 拒绝 INSERT / UPDATE / DELETE / DROP / ALTER / CREATE / ATTACH / COPY / PRAGMA / SET 等；
- 拒绝 `read_csv` / `read_text` / `glob` 等文件函数；
- `max_rows` 限制在 1–1000；
- 超时由 `SQLExecutor` 的真实中断实现；
- 数据库文件不存在时抛错，不创建空库。

### 4.3 结果序列化

DuckDB 可能返回 `Decimal` / `date` 等非 JSON 原生类型。`_jsonable` 先经
`json.dumps(default=str)` 再 `json.loads`，保证跨进程传输稳定。

---

## 5. 配置示例

在 `config/settings.yaml` 的 `mcp.servers` 下添加（默认仍为空）：

```yaml
mcp:
  enabled: true
  servers:
    - name: filesystem
      transport: stdio
      command: python
      args: ["-m", "src.mcp.servers.filesystem"]
      risk_level: low
      permissions: ["tasks:read"]
    - name: database
      transport: stdio
      command: python
      args: ["-m", "src.mcp.servers.database"]
      risk_level: low
      permissions: ["tasks:read"]
```

环境变量：

```dotenv
EAE_MCP_FS_ROOT=F:/Demo/.../data/mcp_sandbox
EAE_MCP_DUCKDB_PATH=F:/Demo/.../data/runtime/wwi.duckdb
```

未设置时分别使用项目内默认路径。

---

## 6. 改动清单

### 6.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/mcp/servers/__init__.py` | 内置服务器包说明 |
| `src/mcp/servers/filesystem.py` | 沙箱只读文件 MCP Server |
| `src/mcp/servers/database.py` | 只读 DuckDB MCP Server |
| `tests/unit/test_mcp_builtin_tools.py` | 3 条 helper 单测 |
| `tests/integration/test_mcp_builtin_servers.py` | 3 条真实 stdio 集成测试 |
| `docs/upgrade/PHASE2_2_REPORT.md` | 本报告 |

### 6.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `config/settings.yaml` | 示例注释补充 filesystem / database |
| `README.md` | Phase 2.2 说明 |

### 6.3 未修改

- Phase 2.1 的注册中心、传输与治理代码。
- 既有 `SQLExecutor` / `SQLTool`（仅复用）。
- 既有 API、Task / Report / Audit、RBAC、迁移。
- 默认配置仍为 `mcp.enabled=false`、`servers=[]`。

---

## 7. 验证结果

### 7.1 静态检查

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m ruff check src tests alembic
```

结果：**All checks passed!**

### 7.2 单元测试

```powershell
python -m pytest tests/unit -q
```

结果：**754 passed**（Phase 2.1 基线 751 + Phase 2.2 新增 3），1 条第三方 LangGraph 弃用警告。

新增 3 条覆盖：

- `_resolve` 允许根内相对路径、拒绝 `..` 穿越；
- `_relative` 不泄露绝对路径；
- `_jsonable` 把 `Decimal` / `date` 转为 JSON 友好值。

### 7.3 真实 stdio MCP 集成

```powershell
$env:MCP_INTEGRATION='1'
python -m pytest tests/integration/test_mcp_stdio.py tests/integration/test_mcp_builtin_servers.py -q
```

结果：**4 passed**。

- Phase 2.1 echo/add Server：1 条（回归）。
- filesystem：
  - 列出 / 读取沙箱内文件；
  - `../outside.txt` 越界读取被拒绝（`ok=False`）。
- database：
  - 真实创建 DuckDB 表并 `list_tables`；
  - `query` 聚合查询返回列与行；
  - `DELETE FROM sales` 被 SQL 守卫拒绝（`ok=False`）。

### 7.4 真实 PostgreSQL 集成（回归）

```powershell
$env:POSTGRES_INTEGRATION='1'
python -m pytest tests/integration/test_postgres_infra.py tests/integration/test_task_report_persistence.py tests/integration/test_auth_rbac.py tests/integration/test_report_objects.py tests/integration/test_department_isolation.py -q
```

结果：**50 passed, 1 skipped**（与 Phase 2.1 一致；skipped 为可选 live MinIO）。

### 7.5 API / SSE 冒烟

```powershell
python -m pytest tests/unit/test_phase6_api_routes.py tests/unit/test_phase6_sse.py tests/unit/test_phase6_stream_evidence.py -q
```

结果：**43 passed**（本阶段未改 API）。

### 7.6 Alembic

无迁移；`head` 仍为 `0006_department_isolation`。

---

## 8. 安全与边界

### 8.1 安全要点

- filesystem 只读；无写 / 删 / 改工具。
- 路径必须落在沙箱根内，`..`、绝对路径、越界符号链接均被拒绝。
- 响应使用相对路径，减少宿主布局泄露。
- database 只读连接；复用既有 SQL 守卫，MCP 通道不绕过安全检查。
- database 文件缺失时失败，不静默创建空库。
- 两个 Server 的权限仍由 Phase 2.1 的服务器配置 `permissions` 与路由权限控制。
- `high` 风险工具仍要求管理员（审批在 Phase 4）。

### 8.2 已知边界

1. **只读**：不能通过 MCP 写文件或写数据库。
2. **沙箱根为单目录**：不支持多根 / 按部门根。
3. **无文件类型白名单**：只按大小与 UTF-8 限制，不拒绝二进制以外的特殊文件。
4. **database 单库**：一个 Server 实例对应一个 DuckDB 文件。
5. **无查询成本预算**：只有超时与行数上限。
6. **HTTP 传输未实服验收**：Phase 2.1 已实现，2.3 可补。

---

## 9. 限制与开放决策

### 9.1 剩余适配器

Phase 2.3 计划：

- **task management**：封装内部 Task API（或直接调用现有路由函数），带部门作用域；
- **email / calendar**：仅在配置存在时可用，未配置返回明确的 `unavailable`，绝不伪造发送成功；
- 每个适配器至少一条真实端到端测试。

### 9.2 写工具与审批

写文件 / 写数据库 / 发邮件都应在 Phase 4 审批能力落地后以 `risk_level: high` 暴露；当前不提供。

### 9.3 前端

Phase 2.4 交付 Tool Center 前端：服务器状态、工具目录、Schema 查看、调用与审计。

---

## 10. 兼容性核对

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 默认 `mcp.enabled=false` / `servers=[]` | 单测 + 应用装配 | 通过 |
| 既有 API / SSE | 43 条冒烟 | 通过 |
| Task / Report / Audit / Auth | 50 条真实 PG 集成 | 通过 |
| `SQLExecutor` / `SQLTool` | 仅复用，未修改 | 通过 |
| Phase 2.1 治理与审计 | MCP 集成回归 | 通过 |
| RBAC 种子 | 未新增权限码 | 通过 |
| Alembic | 无迁移 | 通过 |

---

## 11. 下一阶段建议（Phase 2.3）

1. **task management Server**：封装 `POST/GET /api/tasks`，透传调用者身份（token 或内部签名），保持部门隔离。
2. **email / calendar Server**：配置缺失时返回 `unavailable`；发送类操作标记 `high` 风险并等待审批。
3. **HTTP 传输实服测试**：用 FastMCP `streamable-http` 起本地服务，补一条与 stdio 对称的集成。
4. **统一错误语义**：确保各 Server 的异常在中心侧稳定映射为 `ok=false` 与可读错误。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入 Phase 2.3 的条件。**

理由：

- 两个参考 Server 通过真实 stdio 端到端验证，覆盖发现、调用、越界拒绝与写语句拒绝。
- 默认关闭，754 条单测、50 条真实 PG 集成、4 条 MCP 集成、43 条 API/SSE 冒烟全部通过。
- 未改变既有 API、SQL 安全、RBAC 种子与迁移。
- 剩余适配器与写操作审批已明确记录。

### 12.2 停止点

按用户指示，本阶段完成后不再等待确认，直接进入下一阶段。
