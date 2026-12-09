# Phase 2.3 task / email / calendar 适配器 + HTTP 传输验收交付报告

- 交付日期：2026-12-09
- 交付范围：task management / email / calendar 三个可选 MCP 适配器；按工具覆盖风险与权限；Streamable HTTP 真实服务端到端验收
- 明确不包含：真实 SMTP / 日历供应商验收、审批队列、前端 Tool Center、幂等键与副作用去重、MCP 审计落库
- 基线提交：`08653e0`（`feat: Phase 2.2 built-in filesystem and database MCP servers`）
- 工作分支：`main`
- 结论先行：**三个可选适配器已完成：未配置时明确返回 `unavailable`，绝不伪造发送或写入成功；写 / 发送类工具通过 `tool_overrides` 标记为 `high` 风险，要求管理员。同时补齐 Streamable HTTP 真实服务端到端测试，关闭 Phase 2.1 遗留的 HTTP 未验收缺口。全量单测 767 通过、真实 PG 集成 50 通过 + 1 条 MinIO 可选跳过、MCP 集成 10 通过、API/SSE 冒烟 43 通过。**

---

## 1. 阶段目标与范围

### 1.1 来源

审计方案 Phase 2 要求：

> 优先接入：database（只读 SQL）、filesystem（沙箱）、task management（内部 Task API）。
> email/calendar 适配器：配置存在才可用；未配置明确 `unavailable`，不伪造发送成功。
> Tool Center 前端 + 调用审计页面。

Phase 2.1 交付工具中心，2.2 交付 filesystem / database。2.3 补齐**剩余三类适配器**，并通过真实 HTTP 服务验证 Phase 2.1 的 Streamable HTTP 传输。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| task 适配器 | `src/mcp/servers/tasks.py`：内部 Task API 的只读 + 创建客户端 |
| email 适配器 | `src/mcp/servers/email.py`：SMTP 发送，未配置 `unavailable` |
| calendar 适配器 | `src/mcp/servers/calendar.py`：日历 HTTP API 读写 |
| 按工具治理 | `MCPServerSettings.tool_overrides`：单工具 `risk_level` / `permissions` 覆盖 |
| 传输修复 | `transport.py` 改用 `streamable_http_client`，消除弃用警告 |
| HTTP 验收 | 真实 FastMCP Streamable HTTP 子进程发现 + 调用 |
| 测试 | 13 条单测 + 5 条适配器 stdio 集成 + 1 条 HTTP 集成 |

### 1.3 本阶段明确不做

- 不连接真实 SMTP 服务器或真实日历供应商（无凭据，不做假验收）。
- 不实现审批队列 / 四眼原则（Phase 4）；高风险工具暂时仅管理员可调用。
- 不做前端 Tool Center 与审计页面（Phase 2.4）。
- 不新增 RBAC 种子权限。
- 不实现 `Idempotency-Key` 与副作用去重（列入第 10 章开放风险）。
- 不修改既有 Task / Report / Audit API。

---

## 2. 设计选择

### 2.1 为什么 task 适配器走内部 HTTP API 而不是直接写库

审计方案要求「task management 封装内部 Task API，不直接写库」。直接连 PostgreSQL 会：

- 绕过 RBAC 与部门隔离；
- 产生第二套写入路径，破坏单一事实来源；
- 让审计与状态机分散。

因此适配器只做 HTTP 客户端：`EAE_MCP_TASKS_API` 指向内部 API，可选 `EAE_MCP_TASKS_TOKEN` 透传调用者身份。API 侧继续负责认证、权限、部门过滤与持久化。

### 2.2 为什么未配置返回结构化 `unavailable` 而不是抛错

「未配置」不是故障，而是能力关闭。返回：

```json
{"available": false, "status": "unavailable", "reason": "..."}
```

- 调用仍记为 `ok=true`，便于审计与前端展示；
- 明确 `sent: false` / 无 `event`，不会伪造成功；
- 若抛错，调用方可能把它当成临时故障反复重试，语义更差。

真正的配置错误（如缺 `to`、空标题）仍抛 `ValueError`，由工具中心映射为 `ok=false`。

### 2.3 为什么需要按工具覆盖风险

Phase 2.1 的风险等级是「服务器级」。email / calendar / tasks 都同时暴露只读与副作用工具：

- 若整台服务器设为 `high`，连 `email_status` 都要求管理员，过严；
- 若整台设为 `low`，`send_email` 会被普通用户执行，过松。

因此新增 `tool_overrides`，只对副作用工具提升：

```yaml
tool_overrides:
  send_email: {risk_level: high, permissions: ["tasks:write"]}
```

注册中心在发现与调用时统一应用，避免两条路径不一致。

### 2.4 为什么 HTTP 传输要补真实服务验收

Phase 2.1 已实现 `streamablehttp_client` 调用，但只验证了 stdio。传输层最容易在真实握手、会话与路径上出问题。本阶段用 FastMCP 起真实 HTTP 服务，验证：

- 发现工具；
- 健康状态 `transport=http`；
- 真实调用并拿到结构化结果。

同时把已弃用的 `streamablehttp_client` 换成 `streamable_http_client`（保留旧名回退）。

---

## 3. 配置与数据模型

### 3.1 `MCPServerSettings.tool_overrides`

新增字段：

```python
tool_overrides: dict[str, dict[str, Any]] = {}
```

解析规则（`_parse_tool_overrides`）：

- 仅接受 `tool_overrides` 为映射；
- 工具名为空、规格非映射 → 丢弃；
- 仅保留 `risk_level`（`low` / `medium` / `high`）与 `permissions`（字符串列表）；
- 其他字段（如拼写错误的键）丢弃，避免「以为收紧了其实没生效」。

### 3.2 注册中心应用顺序

`MCPToolCenter._definition()`：

1. 以服务器级 `risk_level` / `permissions` 为默认；
2. 若该工具有覆盖，替换对应字段；
3. 发现（`tools()`）与调用前定位（`_find_tool()`）共用同一函数。

### 3.3 适配器环境变量

| 适配器 | 变量 | 说明 |
| --- | --- | --- |
| tasks | `EAE_MCP_TASKS_API` | 内部 API 基址（含 `/api`）；未设置 → `unavailable` |
| tasks | `EAE_MCP_TASKS_TOKEN` | 可选 Bearer token |
| tasks | `EAE_MCP_TASKS_TIMEOUT` | 默认 15 秒 |
| email | `EAE_MCP_EMAIL_HOST` / `EAE_MCP_EMAIL_FROM` | 必填；缺一即 `unavailable` |
| email | `EAE_MCP_EMAIL_PORT` / `_USER` / `_PASSWORD` / `_TLS` / `_TIMEOUT` | 默认 587 / 空 / 空 / true / 15 |
| calendar | `EAE_MCP_CALENDAR_URL` | 必填；未设置 → `unavailable` |
| calendar | `EAE_MCP_CALENDAR_TOKEN` / `_TIMEOUT` | 可选 / 默认 15 |

密码只从环境变量读取，不写入配置或日志。

---

## 4. 适配器实现

### 4.1 tasks

`src/mcp/servers/tasks.py`

| 工具 | 行为 |
| --- | --- |
| `task_api_status` | 报告是否配置、基址、是否带 token |
| `list_tasks(status=None, limit=20, offset=0)` | `GET {base}/tasks` |
| `get_task(task_id)` | `GET {base}/tasks/{id}` |
| `create_task(question)` | `POST {base}/tasks`（高风险） |

- `limit` 限制 1–200，`offset` 不小于 0；
- 空 `question` 抛 `ValueError`；
- HTTP 错误由 `httpx` 抛出，工具中心记为 `ok=false`；
- 部门隔离由 API 依据 token / 匿名模式执行，适配器不自行推导。

### 4.2 email

`src/mcp/servers/email.py`

| 工具 | 行为 |
| --- | --- |
| `email_status` | 报告 host / port / sender / TLS / 是否认证，不发信 |
| `send_email(to, subject, body)` | 通过 SMTP 发送纯文本邮件（高风险） |

- 收件人支持逗号 / 分号分隔，必须含 `@`；
- `EmailMessage` 自动设置 `From` / `To` / `Subject` / `Date` / `Message-ID`；
- 配置 TLS 时调用 `starttls()`；有用户名时 `login()`；
- 未配置时返回 `available=false`、`status=unavailable`、`sent=false`。

### 4.3 calendar

`src/mcp/servers/calendar.py`

| 工具 | 行为 |
| --- | --- |
| `calendar_status` | 报告是否配置、基址、是否带 token |
| `list_events(start=None, end=None)` | `GET {base}/events` |
| `create_event(title, start, end, description="")` | `POST {base}/events`（高风险） |

- `event_payload` 校验标题非空、起止时间非空；
- 供应商契约在模块文档中明确：`GET/POST {base}/events`；
- 未配置时返回 `unavailable`，不创建本地假数据。

### 4.4 共享工具

`src/mcp/servers/common.py` 提供 `unavailable()` / `available()`，统一「未配置」与「已配置」响应结构，避免各适配器自行发明字段。

---

## 5. 传输层修复

`src/mcp/transport.py`

- 优先导入 `streamable_http_client`；
- 若旧版 SDK 只有 `streamablehttp_client`，回退导入并保持三元组解包；
- 行为不变：短连接、`initialize()` 后执行、结束即关闭。

`tests/integration/test_mcp_http.py` 验证：

1. 启动 `tests/fixtures/mcp_http_server.py`（FastMCP `streamable-http`）；
2. 等待端口就绪并发现 `ping` / `add`；
3. `servers()` 返回 `reachable=true`、`transport=http`；
4. 真实调用 `ping` 与 `add`，校验结果。

---

## 6. API 与治理

本阶段未新增 API。现有 `POST /api/mcp/call` 自动获得按工具覆盖能力：

- `create_task` / `send_email` / `create_event` 配置为 `high`；
- 普通用户调用 → `MCPPermissionError` → 403；
- 管理员可调用；Phase 4 接入审批后改为「管理员或审批通过」；
- 只读工具保持服务器级 `low` / `tasks:read`，不要求管理员。

示例配置：

```yaml
mcp:
  enabled: true
  servers:
    - name: tasks
      transport: stdio
      command: python
      args: ["-m", "src.mcp.servers.tasks"]
      permissions: ["tasks:read"]
      tool_overrides:
        create_task: {risk_level: high, permissions: ["tasks:write"]}
    - name: email
      transport: stdio
      command: python
      args: ["-m", "src.mcp.servers.email"]
      tool_overrides:
        send_email: {risk_level: high, permissions: ["tasks:write"]}
    - name: calendar
      transport: stdio
      command: python
      args: ["-m", "src.mcp.servers.calendar"]
      tool_overrides:
        create_event: {risk_level: high, permissions: ["tasks:write"]}
```

---

## 7. 改动清单

### 7.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/mcp/servers/common.py` | `available` / `unavailable` 共享响应 |
| `src/mcp/servers/tasks.py` | Task API 适配器 |
| `src/mcp/servers/email.py` | SMTP 邮件适配器 |
| `src/mcp/servers/calendar.py` | 日历 HTTP 适配器 |
| `tests/unit/test_mcp_adapters.py` | 13 条适配器 / 覆盖单测 |
| `tests/integration/test_mcp_adapters.py` | 5 条真实 stdio 适配器集成 |
| `tests/integration/test_mcp_http.py` | 1 条真实 Streamable HTTP 集成 |
| `tests/fixtures/mcp_http_server.py` | HTTP 测试用 FastMCP 服务 |
| `docs/upgrade/PHASE2_3_REPORT.md` | 本报告 |

### 7.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/core/config_loader.py` | `tool_overrides` 字段与严格解析 |
| `src/mcp/registry.py` | `_definition()` 统一应用工具级覆盖 |
| `src/mcp/transport.py` | `streamable_http_client` + 旧名回退 |
| `src/mcp/servers/__init__.py` | 文档补充三类适配器 |
| `config/settings.yaml` | tasks / email / calendar 与 `tool_overrides` 示例 |
| `.env.example` | 适配器环境变量模板 |
| `README.md` | Phase 2.3 说明 |

### 7.3 未修改

- Phase 2.1 / 2.2 的注册、治理、filesystem、database 实现。
- Task / Report / Audit / Auth API、RBAC 种子、数据库迁移。
- LangGraph 核心流程与既有工具注册表。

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

结果：**767 passed**（Phase 2.2 基线 754 + Phase 2.3 新增 13），1 条第三方 LangGraph 弃用警告。

新增 13 条覆盖：

- `tool_overrides` 解析归一、非法项丢弃；
- 注册中心按工具应用风险 / 权限，调用时 `high` 触发管理员校验；
- tasks：未配置 `unavailable`、已配置状态、只读工具不抛错；
- email：未配置不假发送、收件人校验、`deliver_email` 使用 TLS / 登录 / 发送；
- calendar：未配置 `unavailable`、事件参数校验。

### 8.3 真实 MCP 集成

```powershell
$env:MCP_INTEGRATION='1'
python -m pytest tests/integration/test_mcp_stdio.py tests/integration/test_mcp_builtin_servers.py tests/integration/test_mcp_adapters.py tests/integration/test_mcp_http.py -q
```

结果：**10 passed**。

- `test_mcp_stdio.py`：1 条（Phase 2.1 echo/add 回归）。
- `test_mcp_builtin_servers.py`：3 条（Phase 2.2 回归）。
- `test_mcp_adapters.py`：5 条
  - tasks 未配置 → `available=false`；
  - tasks 对接本地假 Task API：状态、列表、详情、创建；
  - email 未配置 → `sent=false`；
  - calendar 未配置 → `unavailable`；
  - calendar 对接本地假日历 API：列表、创建。
- `test_mcp_http.py`：1 条真实 Streamable HTTP 发现与调用。

### 8.4 真实 PostgreSQL 集成（回归）

```powershell
$env:POSTGRES_INTEGRATION='1'
python -m pytest tests/integration/test_postgres_infra.py tests/integration/test_task_report_persistence.py tests/integration/test_auth_rbac.py tests/integration/test_report_objects.py tests/integration/test_department_isolation.py -q
```

结果：**50 passed, 1 skipped**（skipped 为 Phase 1.7 可选 live MinIO）。

### 8.5 API / SSE 冒烟

```powershell
python -m pytest tests/unit/test_phase6_api_routes.py tests/unit/test_phase6_sse.py tests/unit/test_phase6_stream_evidence.py -q
```

结果：**43 passed**。

### 8.6 Alembic

无迁移；`head` 仍为 `0006_department_isolation`。

---

## 9. 安全与边界

### 9.1 安全要点

- 未配置明确 `unavailable`，不伪造发送 / 创建成功。
- 副作用工具按工具提升为 `high`，普通用户调用被 403 拒绝。
- Task 适配器不直接写库，认证与部门隔离仍由 API 执行。
- SMTP 密码仅从环境变量读取，不进入配置文件、响应或日志。
- 日历 / Task token 通过请求头转发，不回显。
- HTTP 测试服务仅监听 `127.0.0.1`，测试结束即终止子进程。
- 工具覆盖只允许收紧或显式调整 `risk_level` / `permissions`，未知字段丢弃。

### 9.2 已知边界

1. **未连接真实 SMTP / 日历供应商**：仅用假 SMTP 与本地假 API 验证逻辑；真实凭据环境需部署方自行验收。
2. **无幂等键**：`create_task` / `send_email` / `create_event` 重试可能产生重复副作用；审计方案风险 #7 尚未关闭。
3. **高风险 = 管理员**：审批队列在 Phase 4。
4. **MCP 审计仍为内存**：可经 `audit_sink` 扩展落库。
5. **适配器契约固定**：日历按 `GET/POST {base}/events`，其他供应商需适配层。
6. **Task 适配器未对接真实 FastAPI 实例做集成**：使用等价的本地 JSON API 验证 HTTP 语义；认证链路由既有 API 测试覆盖。

---

## 10. 开放风险与决策

### 10.1 幂等与重复副作用

审计方案将「工具副作用重复」列为高风险。当前 MCP 调用只有重试，没有幂等键。下一阶段应：

- `POST /api/mcp/call` 接受 `Idempotency-Key`；
- 适配器把它传给下游（Task API / 日历）；
- 中心侧记录 key → 结果，重复请求返回同一结果；
- email 发送至少在中心侧去重，避免重试重复发信。

### 10.2 真实供应商验收

- email：部署方配置真实 SMTP 后，可用 `email_status` + 测试收件人验收。
- calendar：需确认供应商 API 与 `{base}/events` 契约的映射。
- tasks：可在启动真实 API 后，用 `EAE_MCP_TASKS_API` 指过去做端到端验证。

### 10.3 权限码是否独立

仍复用 `tasks:read` / `tasks:write`。若要把「调用 MCP」与「提交任务」拆开授权，应新增 `mcp:read` / `mcp:call` 并同步 seed 计数断言。

---

## 11. 兼容性核对

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 默认 `mcp.enabled=false` / `servers=[]` | 单测 + 应用装配 | 通过 |
| 既有 API / SSE | 43 条冒烟 | 通过 |
| Task / Report / Audit / Auth | 50 条真实 PG 集成 | 通过 |
| Phase 2.1 / 2.2 MCP 行为 | 4 条集成回归 | 通过 |
| `tool_overrides` 缺省 | 未配置时行为等同 Phase 2.1 | 通过 |
| 传输接口 | stdio + HTTP 均真实调用 | 通过 |
| RBAC 种子 | 未新增权限码 | 通过 |
| Alembic | 无迁移，head 仍 `0006` | 通过 |

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入 Phase 2.4（Tool Center 前端与调用审计页面）的条件。**

理由：

- 三个可选适配器完成，未配置语义明确，副作用工具受高风险治理。
- stdio 与 Streamable HTTP 均有真实服务端到端验收。
- 767 条单测、50 条真实 PG 集成、10 条 MCP 集成、43 条 API/SSE 冒烟全部通过。
- 未改变既有 API、RBAC 种子、迁移与 LangGraph 流程。
- 幂等与真实供应商验收已作为显式开放风险记录，不阻塞前端阶段。

### 12.2 下一阶段建议（Phase 2.4）

1. Tool Center 前端：服务器状态、工具目录、Schema 查看、风险 / 权限标识。
2. 调用页面：选择工具、填写参数、显示结果与失败原因。
3. 审计页面：调用记录、脱敏参数、耗时、重试次数、熔断状态。
4. 与既有登录 / 角色集成，按权限隐藏不可调用工具。
5. 若时间允许，同时引入 `Idempotency-Key` 基础。

### 12.3 停止点

按用户指示，本阶段完成后不再等待确认，直接进入下一阶段。
