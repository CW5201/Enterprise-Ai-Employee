# Phase 2.4 Tool Center 前端与调用审计页面交付报告

- 交付日期：2026-12-10
- 交付范围：Vue3 工作台新增 MCP Tool Center 页面（服务器、工具目录、调用、调用审计），前端 API 客户端、类型、路由与侧边栏入口
- 明确不包含：审批队列、工具注册 / 编辑 UI、前端登录与 token 管理、浏览器 E2E、后端 API 变更
- 基线提交：`87b1097`（`feat: Phase 2.3 task email calendar MCP adapters and HTTP transport test`）
- 工作分支：`main`
- 结论先行：**Vue3 工作台新增 `/tools` 页面，覆盖服务器状态、工具目录与 Schema、受控调用、调用审计四块能力；MCP 未启用时给出明确提示而不是报错。前端单测 23 通过、`type-check` 与生产构建均通过；后端未改动，ruff 与 MCP 单测回归通过。**

---

## 1. 阶段目标与范围

### 1.1 来源

审计方案 Phase 2 要求：

> Tool Center 前端 + 调用审计页面。
> `/tools`：MCP Tool Center（Server 列表/注册/健康、工具目录与 Schema、权限/风险、调用、审计）。

Phase 2.1–2.3 已完成工具中心后端与内置 / 可选适配器。2.4 交付**前端操作面**，让运维与管理员无需手工调 API 即可查看与调用工具。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 页面 | `src/views/tools/ToolsView.vue`，路由 `/tools` |
| 导航 | 侧边栏「MCP 工具」入口 |
| API 客户端 | `src/api/mcp.ts`：服务器 / 工具 / 调用 / 审计 |
| 类型 | `McpServerStatus` / `McpTool` / `McpCallResult` / `McpAuditRecord` |
| 调用对话框 | JSON 参数输入、结果 / 错误 / 耗时 / 尝试次数展示 |
| 审计页签 | 时间、服务器、工具、结果、风险、耗时、尝试、调用者、错误 |
| 空态 | MCP 未启用提示、无服务器 / 无工具 / 无调用记录提示 |
| 测试 | `parseArguments` 4 条单测；前端全量 23 通过 |

### 1.3 本阶段明确不做

- 不做工具注册 / 编辑 / 删除 UI（配置仍在 `config/settings.yaml`）。
- 不做审批队列 / 通过拒绝操作（Phase 4）。
- 不做前端登录、token 存取与权限守卫（现有工作台尚未接入登录）。
- 不新增或修改后端 API。
- 不做浏览器级 E2E；以类型检查、构建与纯逻辑单测验证。

---

## 2. 设计选择

### 2.1 为什么单页 + 三个页签

服务器状态、工具目录与调用审计是同一工作流的三步：看服务器 → 选工具 → 查调用。放进一个页面用页签切换，减少跳转并保持上下文；也避免为审计单独增加路由。

### 2.2 为什么调用参数用 JSON 文本而不是动态表单

MCP 工具的输入 Schema 是任意 JSON Schema。动态生成完整表单成本高，且容易对 `oneOf` / `$ref` 等结构处理错误。当前：

- 展开行展示完整 Schema，调用对话框再次展示；
- 参数以 JSON 对象文本输入；
- 提交前用纯函数 `parseArguments` 校验必须是对象；
- 后端仍按工具 Schema 做最终校验。

这保证任何工具都能调用，同时不允许把数组 / 原始值误当参数对象。

### 2.3 为什么调用后刷新审计

调用与审计是两次请求。若不刷新，用户刚调用完却在审计页看不到记录，会误以为审计缺失。调用成功后调用 `listMcpAudit`，失败则不覆盖已有列表。

### 2.4 为什么 MCP 未启用用提示而不是错误

默认 `MCP_ENABLED=false`。此时后端列表返回 `[]`，调用返回 503。页面把“空服务器列表”解释为未启用，显示说明与配置方式：

- 不把正常默认态渲染成红色错误；
- 仍保留加载失败（网络 / 5xx）的红色提示，两者语义区分。

### 2.5 风险与权限展示

- 风险等级用颜色区分：`high` 红、`medium` 黄、`low` 绿、其他灰。
- 所需权限直接列出权限码；为空显示 `—`。
- 页面不自行判断“能不能调用”，由后端 403 返回并在对话框展示，避免前端成为权限真相源。

---

## 3. API 客户端与类型

### 3.1 `src/api/mcp.ts`

| 函数 | 请求 |
| --- | --- |
| `listMcpServers(refresh)` | `GET /api/mcp/servers[?refresh=true]` |
| `listMcpTools(refresh)` | `GET /api/mcp/tools[?refresh=true]` |
| `callMcpTool(body)` | `POST /api/mcp/call` |
| `listMcpAudit(limit)` | `GET /api/mcp/audit?limit=...` |

复用既有 `ApiClient`，错误统一转为 `ApiError`，页面直接展示 `message`（包含 HTTP 状态与后端 `detail`）。

### 3.2 `parseArguments`

```ts
parseArguments('')            // {}
parseArguments('{"a":1}')     // {a: 1}
parseArguments('[]')          // throws 参数必须是 JSON 对象
parseArguments('{bad')        // throws 参数不是合法 JSON
```

纯函数，便于在 node 环境单测，不依赖 DOM。

### 3.3 类型

在 `src/types/index.ts` 新增：

- `McpServerStatus`：名称、传输、启用、可达、工具数、错误。
- `McpTool`：`server`、`name`、`qualified_name`、说明、`input_schema`、风险、权限。
- `McpCallBody` / `McpCallResult`：调用请求与统一结果。
- `McpAuditRecord`：时间戳、服务器、工具、结果、耗时、尝试、风险、熔断、调用者、脱敏参数。

字段与 Phase 2.1 后端响应模型一一对应，未改动后端。

---

## 4. 页面实现

`src/frontend/Vue3/src/views/tools/ToolsView.vue`

### 4.1 服务器页签

- 表格列：名称、传输、状态（可达 / 不可达）、启用、工具数、错误。
- 不可达服务器仍显示，错误摘要可悬浮查看。
- 刷新按钮带 `refresh=true`，强制后端重新发现。

### 4.2 工具目录页签

- 展开行显示格式化后的输入 Schema（`<pre>`）。
- 列：`server.tool`、说明、风险标签、所需权限、操作。
- 点击「调用」打开对话框，预填 `{}`。

### 4.3 调用对话框

- 显示工具名、风险、说明、所需权限、Schema。
- 参数文本域（6 行）。
- 「执行调用」：
  - 先 `parseArguments`，非法 JSON 在对话框内提示；
  - 调 `POST /api/mcp/call`；
  - 成功 / 失败均展示结果与耗时、尝试次数；
  - 成功后刷新审计页签数据。
- 后端 403 / 404 / 503 由 `ApiError.message` 展示，不吞错。

### 4.4 调用审计页签

- 列：时间、服务器、工具、结果标签、风险标签、耗时、尝试次数、调用者、错误。
- 时间由秒级时间戳转为本地时间。
- 参数不在此页展示（后端已脱敏，页面只展示结果与错误，避免大对象撑开表格）。

### 4.5 空态与错误态

| 状态 | 展示 |
| --- | --- |
| 加载中 | 表格隐藏，刷新按钮 loading |
| 请求失败 | 红色 `el-alert`，含错误文本 |
| 未启用 / 无服务器 | 蓝色提示：`MCP_ENABLED=false` 与配置方式 |
| 无工具 | “服务器不可达或未配置” |
| 无审计 | “暂无调用记录” |

---

## 5. 路由与导航

- `src/router/index.ts` 新增 `/tools`，标题「MCP 工具中心」。
- `src/components/Sidebar.vue` 新增「MCP 工具」菜单项，图标 `Tools`。
- 既有路由、标题逻辑与布局不变。

---

## 6. 交互与安全边界

- 调用始终走后端 `POST /api/mcp/call`，前端不做权限判定。
- `high` 风险工具由后端要求 `admin`，前端只展示风险与权限。
- 未配置适配器时后端返回 `available=false` / `unavailable`，页面把它作为正常调用结果显示。
- 审计参数脱敏由后端完成；前端不额外请求原始参数。
- 前端不存储工具凭据；SMTP / token 等仍在服务端环境变量。

---

## 7. 改动清单

### 7.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/frontend/Vue3/src/api/mcp.ts` | MCP API 客户端与 `parseArguments` |
| `src/frontend/Vue3/src/api/mcp.test.ts` | 4 条参数解析单测 |
| `src/frontend/Vue3/src/views/tools/ToolsView.vue` | Tool Center 页面 |
| `docs/upgrade/PHASE2_4_REPORT.md` | 本报告 |

### 7.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/frontend/Vue3/src/types/index.ts` | MCP 类型定义 |
| `src/frontend/Vue3/src/router/index.ts` | `/tools` 路由 |
| `src/frontend/Vue3/src/components/Sidebar.vue` | 侧边栏入口 |
| `README.md` | Phase 2.4 说明 |

### 7.3 未修改

- 所有后端代码、API、RBAC、迁移与 MCP 注册中心。
- 既有页面、布局与样式变量。
- 前端构建配置与依赖（未新增 npm 包）。

---

## 8. 验证结果

### 8.1 前端单元测试

```powershell
cd src/frontend/Vue3
npm run test
```

结果：**5 个测试文件、23 passed**（Phase 2.4 新增 4 条 `parseArguments`）。

### 8.2 类型检查

```powershell
npm run type-check
```

结果：**通过**（`vue-tsc -b` 无错误）。

### 8.3 生产构建

```powershell
npm run build
```

结果：**通过**。仅有既有的 chunk 体积提示（主包约 2.2 MB），不是错误。

### 8.4 后端回归

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m ruff check src tests alembic
python -m pytest tests/unit/test_mcp_tool_center.py tests/unit/test_mcp_adapters.py -q
```

结果：**ruff 通过；32 passed**。

后端在 Phase 2.3 已完整验证：767 单测、50 真实 PG 集成 + 1 可选跳过、10 MCP 集成、43 API/SSE 冒烟。本阶段未改后端。

---

## 9. 安全与边界

### 9.1 安全要点

- 前端不是权限真相源；所有调用由后端重新校验权限、风险、熔断与审计。
- 高风险工具在页面上有明确红色标识与权限提示。
- 错误信息直接来自后端，包含状态码，便于排障。
- 参数输入被限定为 JSON 对象，避免误传数组 / 原始值。
- 不在前端持久化任何工具凭据或 SMTP 密码。

### 9.2 已知边界

1. **无登录 / token 注入**：工作台仍按既有匿名 / `off` 模式运行；接入登录后需要在 `ApiClient` 统一加 `Authorization`。
2. **无浏览器 E2E**：以单测、类型检查与构建验证；页面渲染未用 Playwright 跑通。
3. **无工具注册 UI**：服务器与工具仍通过 YAML 配置。
4. **无审批操作**：高风险工具仅管理员可调用，审批在 Phase 4。
5. **审计仅显示最近 100 条**：后端上限 1000，页面固定取 100；分页留待后续。
6. **大结果展示**：调用结果以 `<pre>` 全量格式化，超大返回可能影响渲染性能。

---

## 10. 开放决策

### 10.1 工具调用参数表单

后续可基于 `input_schema` 生成基础表单（字符串 / 数字 / 布尔 / 枚举），并保留 JSON 模式作为高级入口。当前不做的原因是 Schema 复杂度与错误处理成本较高。

### 10.2 审计分页与筛选

后端 `GET /api/mcp/audit` 已有 `limit`，尚无 offset / 时间过滤。若调用量大，应补充分页与按服务器 / 结果筛选，并在页面加筛选栏。

### 10.3 登录接入

Phase 1.6 已有认证 API，但前端尚未接入。接入后：

- `ApiClient` 统一注入 token；
- 401 时跳转登录 / 刷新；
- 按角色隐藏无权限工具（仅展示层，后端仍强制）。

---

## 11. 兼容性核对

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 既有页面与路由 | 未修改既有路由，type-check / build | 通过 |
| 后端 API | 未改动 | 通过 |
| `MCP_ENABLED=false` | 页面空态提示 | 通过（由后端 `[]` 驱动） |
| 高风险治理 | 仍由后端 403 | 通过 |
| 新增依赖 | 无 | 通过 |
| 前端测试 | 23 passed | 通过 |
| 生产构建 | `vite build` 成功 | 通过 |

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入 Phase 2.5 / Phase 3 的条件。**

理由：

- Tool Center 前端覆盖服务器、工具、调用与审计，且未启用时有明确空态。
- 前端单测 23、类型检查与生产构建全部通过；后端回归 32 条 MCP 单测通过。
- 未改动后端、既有页面与依赖，兼容性风险低。
- 登录接入、审批、分页等缺口已明确记录，不阻塞后续阶段。

### 12.2 下一阶段建议

1. **Phase 2.5（可选）**：前端登录 / token 注入、审计分页与筛选、工具调用结果下载。
2. **Phase 3**：Enterprise Skill Center（技能注册、版本、参数 Schema、权限与测试）。
3. **Phase 4**：工作流与人工审批；届时把 `high` 风险工具从「仅管理员」改为「管理员或审批通过」。
4. **幂等**：为 `POST /api/mcp/call` 增加 `Idempotency-Key`，关闭重复副作用风险。

### 12.3 停止点

按用户指示，本阶段完成后不再等待确认，直接进入下一阶段。
