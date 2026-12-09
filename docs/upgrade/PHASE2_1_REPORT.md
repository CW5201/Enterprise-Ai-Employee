# Phase 2.1 MCP Tool Center 基础交付报告

- 交付日期：2026-12-09
- 交付范围：MCP 服务器配置、stdio / Streamable HTTP 传输、工具发现与健康、Schema / 风险 / 权限编目、受治理调用、调用审计、只读与调用 API
- 明确不包含：具体业务 MCP Server 适配器（database / filesystem / task / email / calendar）、审批队列、前端 Tool Center 页面、MCP 资源与 Prompt 能力
- 基线提交：`0006135`（`feat: Phase 1.8 department data isolation`）
- 工作分支：`main`
- 结论先行：**MCP Tool Center 后端基础已完成并默认关闭。启用后可发现 stdio / HTTP MCP 服务器的工具，按 Schema、风险等级与权限受控调用，带重试、熔断与脱敏审计。真实 stdio MCP 服务器已端到端验证；HTTP 传输已实现但未对真实远端服务验收。全量单测 751 通过、真实 PG 集成 50 通过 + 1 条 MinIO 可选跳过、API/SSE 冒烟 43 通过、真实 stdio MCP 集成 1 通过。**

---

## 1. 阶段目标与范围

### 1.1 来源

审计方案 Phase 2（MCP Tool Center）交付项：

> MCP Server 注册/发现/健康检查；stdio + Streamable HTTP。
> 工具 Schema/权限/风险等级；超时/重试/熔断/审计。
> 优先接入：database（只读 SQL）、filesystem（沙箱）、task management（内部 Task API）。
> email/calendar 适配器：配置存在才可用；未配置明确 `unavailable`，不伪造发送成功。
> Tool Center 前端 + 调用审计页面。

Phase 2 体量较大，按 Phase 1 的增量节奏拆分为 2.1–2.5。本阶段 **2.1** 先交付**可运行的后端基础**：注册、发现、健康、编目、治理调用与审计 API。具体业务适配器、审批与前端页面进入 2.2–2.5。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 配置 | `mcp`（enabled / 缓存 / 熔断参数 / `servers` 列表），默认关闭 |
| 传输 | 官方 `mcp==1.30.0` SDK：stdio 与 Streamable HTTP |
| 注册中心 | `MCPToolCenter`：发现、健康、Schema / 风险 / 权限编目 |
| 治理 | 权限校验、高风险阻止、超时、重试、每服务器熔断 |
| 审计 | 每次调用记录，敏感参数脱敏 |
| API | `GET /api/mcp/servers`、`GET /api/mcp/tools`、`GET /api/mcp/audit`、`POST /api/mcp/call` |
| 测试 | 19 条单元测试（fake backend + 应用装配）与 1 条真实 stdio 集成测试 |

### 1.3 本阶段明确不做

- 不接入 database / filesystem / task / email / calendar 等具体 MCP Server。
- 不实现审批队列与四眼原则（Phase 4）；高风险工具暂时直接阻止非管理员调用。
- 不做 MCP Resources / Prompts / Sampling；只处理 Tools。
- 不做前端 Tool Center 页面。
- 不改变既有工具注册表 `ToolRegistry` 与 LangGraph 工具调用路径。
- 不新增 RBAC 种子权限，复用现有权限码。

---

## 2. 设计选择

### 2.1 为什么先做「后端基础」而不是直接堆业务 Server

MCP Tool Center 的风险不在「连上一个 Server」，而在**治理**：谁能调用、什么风险、失败如何退避、调用如何审计。若先接业务 Server，治理逻辑会散落在各适配器里。2.1 先固定注册中心、传输协议与治理边界，2.2 起的适配器只需声明元数据即可复用同一套策略。

### 2.2 为什么注册中心依赖 `ToolBackend` 协议而非 SDK

- 单元测试可注入 fake backend，不需要每次 spawn 子进程或起 HTTP 服务。
- SDK 只在 `SDKToolBackend` 一处出现，未来替换或升级 SDK 影响面小。
- 发现 / 健康 / 重试 / 熔断 / 审计等纯逻辑与传输解耦，易于确定性测试。

### 2.3 为什么每次操作短连接

每个发现 / 调用 / ping 打开一个会话，完成后关闭：

- 无长连接状态需要跨请求维护，避免事件循环与 FastAPI sync 线程的耦合；
- MCP Server 崩溃不会留下半死连接；
- 代价是每次多一次握手；2.1 以正确性与可运维性优先，后续可加连接池。

### 2.4 危险默认：默认关闭

`MCP_ENABLED=false` 时：

- 不导入 / 不 spawn 任何子进程；
- 不发起任何外部 HTTP；
- 列表接口返回空数组，调用接口返回 `503`。

这保证既有部署升级后行为完全不变。

### 2.5 权限复用而非新增种子

本阶段没有新增 `mcp:*` 权限码，而是复用：

- 读：`tasks:read`
- 调用：`tasks:write`
- 调用审计：`audit:read`

原因：Phase 1.8 明确不改变既有 seed 权限集合；MCP 工具本质是任务执行工具，复用语义合理。若后续需要独立授权，可在不破坏现有角色的前提下新增 `mcp:read` / `mcp:call`。

### 2.6 风险等级与审批的过渡处理

- `low` / `medium`：要求调用者具备服务器配置的全部 `permissions`。
- `high`：在权限之外额外要求 `admin` 角色。

真正的审批队列在 Phase 4；本阶段**宁可阻止也不放行**，避免高风险工具在无审批能力时被执行。

---

## 3. 配置与数据模型

### 3.1 `MCPSettings`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `enabled` | `false` | 总开关 |
| `health_cache_seconds` | `30` | 健康结果缓存 |
| `discovery_cache_seconds` | `60` | 工具发现缓存 |
| `failure_threshold` | `3` | 连续失败多少次后熔断 |
| `circuit_cooldown_seconds` | `30` | 熔断冷却时间 |
| `servers` | `[]` | 服务器列表 |

### 3.2 `MCPServerSettings`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `name` | — | 唯一名称 |
| `transport` | `stdio` | `stdio` / `http`（`streamable_http` 归一为 `http`） |
| `command` / `args` / `env` / `cwd` | — | stdio 启动参数 |
| `url` | — | Streamable HTTP 地址 |
| `enabled` | `true` | 单服务器开关 |
| `timeout_seconds` | `30` | 会话读超时 |
| `max_retries` | `0` | 失败重试次数 |
| `risk_level` | `low` | `low` / `medium` / `high` |
| `permissions` | `[]` | 调用所需权限码 |

配置解析做了归一与裁剪：非法 transport 回落 `stdio`，非法 risk 回落 `low`，空名称的服务器被丢弃。

### 3.3 编目模型

`MCPToolDefinition` 聚合：`server`、`name`、`description`、`input_schema`、
`risk_level`、`permissions`、`qualified_name`（`server.tool`）。工具 Schema 直接来自 MCP `inputSchema`，不做二次解释。

---

## 4. 传输层

`src/mcp/transport.py`

### 4.1 `ToolBackend` 协议

```python
class ToolBackend(Protocol):
    def list_tools(self, server) -> list[dict]: ...
    def call_tool(self, server, name, arguments) -> dict: ...
    def ping(self, server) -> bool: ...
```

### 4.2 `SDKToolBackend`

- stdio：`StdioServerParameters(command, args, env, cwd)` + `stdio_client` + `ClientSession`。
- http：`streamablehttp_client(url)` + `ClientSession`。
- 每次操作 `initialize()` 后执行，读完即关闭。
- 读超时由 `ClientSession(read_timeout_seconds=timeout_seconds)` 控制。
- 异常统一包装为 `MCPBackendError`，错误文本截断、不泄露凭据。

### 4.3 同步 / 异步桥接

API 路由是同步 `def`，SDK 是异步。`run_sync()`：

- 无运行中的事件循环 → `asyncio.run`；
- 已有事件循环 → 在私有线程中 `asyncio.run`，避免 `RuntimeError`。

### 4.4 结果归一

MCP `CallToolResult` 归一为：

```json
{"is_error": false, "content": ["..."], "structured": {...}, "meta": {...}}
```

文本内容汇总为 `content` 列表；结构化输出放 `structured`。

---

## 5. 注册中心与治理

`src/mcp/registry.py` — `MCPToolCenter`

### 5.1 发现与健康

- `tools(refresh=False)`：遍历启用的服务器，按 `discovery_cache_seconds` 缓存；
  单个服务器失败只跳过并记录日志，不让整个列表 500。
- `servers(refresh=False)`：返回 `MCPServerStatus`（enabled / reachable /
  tool_count / error），按 `health_cache_seconds` 缓存。
- 禁用的服务器仍出现在状态列表，但标注 `disabled`，不触发发现。

### 5.2 调用流程

1. 校验总开关启用；
2. 校验服务器存在且启用（否则 404）；
3. 发现并定位工具（否则 404）；
4. 权限 / 风险校验（否则 403）；
5. 熔断检查（打开则 503）；
6. 按 `1 + max_retries` 次尝试调用；
7. 成功重置失败计数；失败累计并可能打开熔断；
8. 写入审计并返回统一结果。

### 5.3 熔断

- 每个服务器独立计数；
- 连续失败达到 `failure_threshold` → 打开 `circuit_cooldown_seconds`；
- 冷却期内调用直接 `MCPCircuitOpenError`（路由映射 503）；
- 冷却后允许再次尝试，成功即清零。

### 5.4 审计

- 每条记录含：时间、server、tool、ok、error、duration_ms、attempts、
  risk_level、circuit_open、user、input。
- `input` 对 `password` / `secret` / `token` / `api_key` / `authorization`
  等键递归替换为 `***`。
- 内存保留最近 1000 条；可选 `audit_sink` 供后续落库。
- 审计写入失败不影响调用结果。

---

## 6. API

| 方法 | 路径 | 权限 | 行为 |
| --- | --- | --- | --- |
| GET | `/api/mcp/servers` | `tasks:read` | 服务器健康 / 工具数，`refresh=true` 强制刷新 |
| GET | `/api/mcp/tools` | `tasks:read` | 工具目录（Schema / 风险 / 权限） |
| POST | `/api/mcp/call` | `tasks:write` | 受治理调用一个工具 |
| GET | `/api/mcp/audit` | `audit:read` | 最近调用（倒序，参数脱敏） |

错误映射：

| 异常 | HTTP |
| --- | --- |
| `MCPDisabledError` | 503 |
| `MCPServerNotFoundError` / `MCPToolNotFoundError` | 404 |
| `MCPPermissionError` | 403 |
| `MCPCircuitOpenError` | 503 |

路由挂载在 `create_app()`，与既有 `/api/*` 一样受 `require_authenticated` 保护；
`off` / `optional` 模式下匿名仍可访问，`required` 模式下必须带有效 token。

---

## 7. 改动清单

### 7.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/mcp/__init__.py` | 包入口与导出 |
| `src/mcp/errors.py` | MCP 错误类型与 HTTP 映射码 |
| `src/mcp/models.py` | 工具定义 / 服务器状态 / 调用结果 |
| `src/mcp/transport.py` | `ToolBackend` 协议 + `SDKToolBackend` |
| `src/mcp/registry.py` | `MCPToolCenter`（发现 / 治理 / 熔断 / 审计） |
| `src/api/routes/mcp.py` | `/api/mcp/*` 路由与响应模型 |
| `tests/unit/test_mcp_tool_center.py` | 19 条单元测试 |
| `tests/integration/test_mcp_stdio.py` | 真实 stdio MCP 集成（可选门控） |
| `tests/fixtures/mcp_echo_server.py` | FastMCP echo/add 示例服务器 |
| `docs/upgrade/PHASE2_1_REPORT.md` | 本报告 |

### 7.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/core/config_loader.py` | `MCPServerSettings`、`MCPSettings`、`Settings.mcp` |
| `config/settings.yaml` | `mcp` 配置段（默认关闭） |
| `.env.example` | `MCP_*` 环境变量 |
| `src/api/main.py` | 挂载 `mcp_router` |
| `requirements.txt` / `pyproject.toml` | 声明 `mcp==1.30.0` |
| `README.md` | Phase 2.1 说明 |

### 7.3 未修改

- 既有 `ToolRegistry`、LangGraph 工具调用、Task / Report / Audit 路由。
- 既有 URL、响应模型、SSE 事件。
- RBAC 种子权限与角色。
- Phase 1 的数据库迁移。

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

结果：**751 passed**（Phase 1.8 基线 732 + Phase 2.1 新增 19），1 条第三方 LangGraph 弃用警告。

新增 19 条覆盖：

- 配置解析：transport / risk 归一、空名称过滤、默认关闭。
- 关闭态：列表为空、调用抛 `MCPDisabledError`。
- 发现：Schema / 风险 / 权限编目、缓存与 `refresh`。
- 健康：可达与不可达、工具计数、禁用服务器不触发发现。
- 调用：成功、审计、参数脱敏、未知工具、缺权限、超级用户放行、高风险需管理员。
- 可靠性：重试后成功、熔断打开与冷却恢复。
- API：路由映射（503 / 403）、列表与审计、应用装配关闭态。

### 8.3 真实 stdio MCP 集成

```powershell
$env:MCP_INTEGRATION='1'
python -m pytest tests/integration/test_mcp_stdio.py -q
```

结果：**1 passed**。

- 使用 `tests/fixtures/mcp_echo_server.py`（FastMCP）真实启动 stdio 子进程。
- 验证服务器可达、发现 `echo` / `add` 两个工具。
- 真实调用 `echo` 与 `add`，校验返回内容与结构化输出。
- 审计记录两条成功调用。

### 8.4 真实 PostgreSQL 集成（回归）

```powershell
$env:POSTGRES_INTEGRATION='1'
python -m pytest tests/integration/test_postgres_infra.py tests/integration/test_task_report_persistence.py tests/integration/test_auth_rbac.py tests/integration/test_report_objects.py tests/integration/test_department_isolation.py -q
```

结果：**50 passed, 1 skipped**（与 Phase 1.8 一致；skipped 为可选 live MinIO）。

### 8.5 API / SSE 冒烟

```powershell
python -m pytest tests/unit/test_phase6_api_routes.py tests/unit/test_phase6_sse.py tests/unit/test_phase6_stream_evidence.py -q
```

结果：**43 passed**。

### 8.6 Alembic

本阶段无迁移。`python -m alembic current` 仍为 `0006_department_isolation (head)`。

---

## 9. 安全与边界

### 9.1 安全要点

- 默认关闭：不 spawn 子进程、不发起外部请求。
- 工具必须由服务器发现后才可调用，未知工具直接 404。
- 权限按服务器配置的最小集合校验；超级用户放行。
- 高风险工具在无审批能力时直接拒绝非管理员，**不放行**。
- 熔断避免故障服务器拖垮 API。
- 审计参数脱敏，错误文本截断，避免凭据泄漏。
- stdio `env` 仅合并服务器显式配置与当前进程环境，不写入日志。

### 9.2 已知边界

1. **工具参数信任**：当前把工具返回值作为数据返回，未做 Prompt Injection 内容隔离；这属于 Phase 6 安全加固。
2. **高风险 = 管理员**：过渡策略，Phase 4 接入审批后应改为「管理员或审批通过」。
3. **审计仅内存**：默认不落 PostgreSQL；可通过 `audit_sink` 扩展。
4. **无工具级限流 / 并发预算**：只有超时、重试与熔断。
5. **HTTP 传输未对真实远端服务验收**：仅实现并复用同一会话逻辑。
6. **短连接开销**：每次调用重新握手，高频场景需要连接复用。

---

## 10. 限制与开放决策

### 10.1 具体业务 Server 的接入顺序

审计方案建议优先 database（只读 SQL）、filesystem（沙箱）、task management。2.2 计划：

- database：复用 `src/core/sql_executor.py` 的只读 DuckDB 能力，不新开写通道。
- filesystem：限定沙箱根目录，拒绝路径穿越。
- task management：调用内部 Task API，不直接写库。

### 10.2 权限码是否独立

当前复用 `tasks:*` / `audit:read`。若后续需要「允许调用 MCP 但不允许提交任务」，应新增 `mcp:read` / `mcp:call` 并更新种子；这会改变 seed 计数，需要在同一提交内更新相关断言。

### 10.3 HTTP 传输验收

后续可用 FastMCP 的 `streamable-http` 传输起一个本地服务，补一条与 stdio 对应的集成测试。

---

## 11. 兼容性核对

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 默认 `MCP_ENABLED=false` | 单测 + 应用装配测试 | 通过 |
| 既有 API / SSE | 43 条冒烟 | 通过 |
| Task / Report / Audit / Auth | 50 条真实 PG 集成 | 通过 |
| 既有 `ToolRegistry` | 未修改 | 通过 |
| LangGraph 核心流程 | 未修改 | 通过 |
| RBAC 种子 | 未新增权限码 | 通过 |
| 新增依赖 | 仅 `mcp==1.30.0` | 已声明 |
| Alembic | 无迁移，head 仍 `0006` | 通过 |

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入 Phase 2.2（具体 MCP Server 适配器）的条件。**

理由：

- 注册 / 发现 / 健康 / 编目 / 治理 / 熔断 / 审计完整闭环，真实 stdio 端到端验证通过。
- 默认关闭，751 条单测、50 条真实 PG 集成、43 条 API/SSE 冒烟全部通过。
- 未改变既有 API、工具注册表、LangGraph 流程与 RBAC 种子。
- 已知缺口（HTTP 实服验收、审计落库、审批）已记录，均不阻塞 2.2。

### 12.2 下一阶段建议（Phase 2.2）

1. **database MCP Server**：只读 SQL，复用 SQL 白名单与超时，禁止写语句。
2. **filesystem MCP Server**：沙箱根目录、路径穿越防护、大小限制。
3. **task management MCP Server**：封装内部 Task API，带部门作用域。
4. 每个适配器至少一条真实 stdio / HTTP 端到端调用。
5. 工具元数据补充 `risk_level` 与 `permissions`，复用 2.1 的治理策略。

### 12.3 停止点

按用户指示，本阶段完成后不再等待确认，直接进入下一阶段。
