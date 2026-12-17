# Phase 7.3 报告：前端登录链路、四眼审批与 Playwright 端到端验收

## 1. 阶段目标与范围

Phase 7.3 分三部分：

- **7.3A 后端**：`/api/auth/status`、管理员 + 审批人种子（已完成，纳入本阶段复核）；
- **7.3B 前端**：登录页、token 管理、路由守卫、401 处理、SSE/下载携带 token、Header 用户菜单；
- **7.3C E2E**：Playwright 驱动真实 Docker 栈走完「任务 → 审批 → 恢复 → Trace → 报告」七步链路。

硬约束：`EAE_AUTH_MODE=off` 时前端保持旧行为（无 token、不跳转）；真实密码只来自环境变量。

## 2. 前端登录链路

新增/改动：

| 文件 | 作用 |
|---|---|
| `src/api/session.ts` | token 读写的纯函数，`storage` 可注入（测试用 MemoryStorage） |
| `src/api/auth.ts` | `status` / `login` / `me` / `logout` |
| `src/stores/auth.ts` | Pinia store：`bootstrap` / `login` / `logout` / `authenticated` |
| `src/views/auth/LoginView.vue` | 登录页；开放模式下显示「进入工作台」 |
| `src/router/index.ts` | `/login` 路由 + 全局守卫 |
| `src/api/client.ts` | 请求注入 `Authorization`；401 回调 |
| `src/main.ts` | 注册 401 → 跳 `/login` |

设计要点：

- token 存 `localStorage['eae.token']`；`session.ts` 不依赖浏览器全局，便于单元测试；
- `authenticated = Boolean(user)`：只有服务端返回有效用户时才算登录，
  避免「本地有 token 但已失效」造成假登录；
- 401 处理用回调注册（`setUnauthorizedHandler`），`api/*` 不直接依赖 router/pinia，
  从而避免循环引用；
- 登录/状态接口自身的 401 不算会话失效（`shouldEndSession`），否则登录失败会误跳转。

## 3. 开放模式兼容

- 启动时调用 `/api/auth/status`：
  - `mode=off`：不要求登录，不写 token，直接进入工作台（与旧行为一致）；
  - `mode=required` 且未登录：守卫跳 `/login`。
- Header 仅在 `mode=off` 时显示「演示模式」标签；`required` 模式不显示。
- E2E 第 1 步显式断言：required 模式下「演示模式」计数为 0。

## 4. SSE 与报告下载携带 token

- SSE 用 `fetch` + `ReadableStream` 而非 `EventSource`（`EventSource` 不能加请求头），
  在 `stream.ts` 统一注入 `Authorization`；
- 报告下载改为 `fetch` + `blob` + 临时 `<a>`：`<a href>` 无法携带 Authorization，
  旧实现会被 401 挡下；
- 其他 `api/*` 统一走 axios 实例，拦截器负责加 token。

## 5. 路由守卫与用户菜单

- 全局守卫：未认证且 `required` → `/login?redirect=...`；已认证访问 `/login` → 回工作台；
- Header 用户菜单显示 `display_name` + 主角色；提供「退出登录」（`logout` 后清 token、回 `/login`）。

## 6. 后端：状态接口与双账号种子

- `GET /api/auth/status`：公开、任何模式都可用，返回 `mode/required/authenticated/user`，
  让 SPA 无需靠散落的 401 推断模式；
- `src/auth/seed.py`：在 `EAE_ADMIN_*` 之外新增 `EAE_APPROVER_*`，
  审批人角色固定为 `employee`（`tasks:read` + `tasks:write`，刚好够审批，不多给）；
- 四眼原则要求审批人与申请人不是同一账号，因此一条命令演示必须有两个身份。

## 7. Playwright 七步链路

`e2e/tests/demo-chain.spec.ts`：

1. 管理员登录；
2. 提交知识类任务（SSE），等待答案，点击「查看 Trace」并记录 URL；
3. 启动 `weekly_report_flow`（`send_email=true`），等待「等待审批」；
4. 退出管理员，审批人登录，展开审批行断言 `[EMAIL_REDACTED]`，点击「通过」并确认；
5. 管理员登录，点击「恢复」，等待「已完成」；
6. 访问第 2 步的 Trace URL，断言 `trace-summary` 可见且无「Trace 加载失败」；
7. 打开报告中心下载，断言 Markdown 非空、以 `#` 标题开头、正文不含原始邮箱格式。

配置（`e2e/playwright.config.ts`）：

- `testDir=./tests`，`workers=1`、`fullyParallel=false`（链路有顺序）；
- `timeout=180s`；CI 下 1 次重试，本地不重试（暴露 flake）；
- 无 `webServer`：`docker compose up` 就是被测栈；
- `baseURL` 默认 `http://localhost:5173`，可用 `EAE_E2E_BASE_URL` 覆盖；
- 失败保留 trace / screenshot / video，CI 失败时上传 artifact。

## 8. E2E 环境与夹具

`docker/docker-compose.e2e.yml`（叠加在 base 上）：

- `EAE_AUTH_MODE=required`；
- 管理员 + 审批人双账号；
- `SKILLS_ENABLED=true`、`SKILLS_APPROVAL_STORE=postgres`、`SKILLS_FOUR_EYES=true`；
- `WORKFLOWS_ENABLED=true`、`WORKFLOWS_STORE=postgres`、`WORKFLOWS_CHECKPOINTER=postgres`；
- `TRACE_ENABLED=true`、`TRACE_STORE=postgres`。

`scripts/make_e2e_duckdb.py` 生成 3 张表、12 周的小型 WWI 夹具，替代 32 MB 的真实
`data/runtime/wwi.duckdb`（后者被 `.gitignore` 忽略，CI 拿不到）。E2E 工作流在构建镜像前生成它，
且脚本**不会**用 `--force` 覆盖本地真实库。

`docker/.env.e2e.example` 提供一次性验收凭据（非生产密钥），CI 用工作流级环境变量覆盖。

## 9. E2E 发现的三个真实缺陷（已修复）

浏览器验收不是「截图好看」，它抓到了单测覆盖不到的断点：

### 9.1 流式任务「查看 Trace」无效

- 现象：点击「查看 Trace」后 URL 仍是 `/tasks`。
- 原因：后端 `completed` SSE 事件带 `request_id`，前端 `completed` 分支没有把它写入
  `finalState`，`openTrace()` 得到空 id 直接返回。
- 修复：`TasksView.vue` 在 `completed` 分支写入 `request_id`。

### 9.2 审批人看不到管理员的审批（部门隔离误伤四眼）

- 现象：审批人登录后审批中心为空。
- 原因：管理员种子带 `department_code="default"`，审批人种子没有部门（`None`）；
  `DataScope` 对 employee 是隔离的，`department_id=None` 只能看到 `department_id IS NULL` 的记录。
- 修复：`src/auth/seed.py` 让审批人也进 `default` 部门。部门隔离仍然生效，
  只是两个演示账号共享同一部门。

### 9.3 审批载荷只掩码了凭据键，没有脱敏 PII

- 现象：审批载荷里的收件人 `ops@example.com` 原样出现。
- 原因：`approval_queue._redact` 只按「敏感键名」替换 `***`，不认识邮箱文本。
- 修复：改用统一策略 `src.core.pii_redaction.redact_value`，
  凭据仍是 `***`，邮箱变成 `[EMAIL_REDACTED]`，并在写入时生效，
  因此审批 UI、审计、PostgreSQL 行三处看到的是同一份脱敏副本。

同时修正了测试定位方式：Element Plus 会把 `data-testid` 透传到内部 `<input>`/`<textarea>`，
所以 spec 直接对 testid 元素 `fill`，不再 `.locator('input')` 再找一层。

## 10. 验证结果

| 项 | 结果 |
|---|---|
| 后端单元测试 | 1167 passed |
| 前端单元测试 | 12 文件 / 65 测试通过 |
| 前端 type-check | 通过 |
| 前端 build | 通过 |
| Playwright 七步链路 | **1 passed（本地 10.6s；GitHub Actions 10s）** |
| 真实 PostgreSQL 集成 | 87 passed |
| GitHub Actions `e2e`（run `50060253769`） | **success**：栈构建启动 90s、健康等待 6s、Playwright 10s |

E2E 运行方式：

```bash
cp docker/.env.e2e.example .env.e2e
python scripts/make_e2e_duckdb.py
docker compose --env-file .env.e2e \
  -f docker/docker-compose.yml -f docker/docker-compose.e2e.yml up -d --build
cd e2e && npm ci && npx playwright install chromium && npx playwright test
```

## 11. 已知限制

1. 本机 Docker Hub 不可达，早期本地 E2E 用 `MINIO_ENABLED=false` 的临时 override 运行，
   报告正文回退到 PostgreSQL 副本。首跑发现官方 `minio/minio` 镜像已从 Docker Hub 移除，
   默认镜像改为社区维护的 `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`（同源 MinIO 服务端，
   模板支持 `MINIO_IMAGE` 覆盖）；本机经镜像源拉取并验证健康端点与 minio 客户端对象读写
   通过，CI E2E 使用真实服务并 healthy。
2. E2E 使用固定演示数据（`weekly_report_flow`、`ops@example.com`、两个演示账号）；
   修改种子或工作流定义时需要同步更新 spec。
3. 任务步骤使用知识类问题 + fake RAG，避免依赖 DuckDB 大文件；周报步骤使用小型夹具。
4. 四眼审批依赖两个账号；单账号模式无法完成审批链路。
5. 浏览器仅验证 Chromium；未覆盖 Firefox/WebKit。

## 12. 结论与交付清单

- [x] 登录页 + token 管理 + 路由守卫 + 401 跳转；
- [x] 开放模式与 required 模式兼容；
- [x] SSE / 报告下载携带 token；
- [x] 双账号种子与四眼审批；
- [x] Playwright 七步验收；
- [x] 修复 E2E 发现的三个真实缺陷；
- [x] 本地真实栈跑通并留下可复现命令；
- [x] GitHub Actions `e2e` 真实 runner 首跑通过（run `50060253769`）。

Phase 7.4 负责把这些结果写入 README / ARCHITECTURE 与总报告。
