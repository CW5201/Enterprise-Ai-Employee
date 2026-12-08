# Phase 1.6 Auth / RBAC 基础交付报告

- 交付日期：2026-12-08
- 交付范围：本地登录、服务端会话、角色 / 权限基础、`/api/audit` 权限保护、开发种子
- 明确不包含：JWT / OIDC、前端登录页、部门数据隔离、用户管理后台、限流、TLS
- 基线提交：`5ed7453`（`feat: Phase 1.5 Docker Compose PostgreSQL integration`）
- 工作分支：`main`
- 结论先行：**新增可选认证与 RBAC 基础，默认 `EAE_AUTH_MODE=off`，旧 API 行为不变。使用 PostgreSQL 保存用户、角色、权限与会话；token 为不透明随机串，只存 SHA-256 哈希，登出与刷新都由服务端真实生效。已在真实 PostgreSQL 16.16 上验证登录、失败、刷新、登出、过期、角色 403、`required` 401 与迁移升降级。**

---

## 1. 阶段目标与范围

### 1.1 来源

审计方案 Phase 1 交付项：

> Auth / RBAC 基础：登录、刷新、登出、当前用户、角色 / 权限、部门、开发种子管理员。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 数据库 | `departments`、`users`、`roles`、`permissions`、`role_permissions`、`user_roles`、`auth_sessions` |
| 迁移 | Alembic `0004_auth_rbac_foundation` |
| 密码 | 标准库 `hashlib.scrypt`，salt 随机，自描述格式 |
| Token | 256-bit 随机串，仅保存 SHA-256；支持真实刷新 / 登出 / 过期 |
| 模式 | `EAE_AUTH_MODE=off \| optional \| required`，默认 `off` |
| API | `POST /api/auth/login`、`GET /api/auth/me`、`POST /api/auth/refresh`、`POST /api/auth/logout` |
| RBAC | `admin` / `auditor` / `employee` 三个内置角色；`audit:read` 保护 `/api/audit*` |
| 种子 | `python -m src.auth.seed`，权限 / 角色幂等创建，管理员从环境变量创建 |

### 1.3 本阶段明确不做

- 不引入 JWT、OIDC、加密 / 密码库依赖。
- 不改动现有 API URL、响应结构、SSE 语义。
- 不为 Task / Report / Audit 增加 `owner_id` / `department_id` 数据隔离。
- 不实现用户管理 API、密码重置、MFA、限流。
- 不做前端登录页与路由守卫（Phase 6 前端保持原样）。

---

## 2. 为什么使用不透明 Token

审计方案提到 JWT/OIDC，但本阶段的目标是**可验证的安全底座**，而不是一次性引入完整身份平台。

选择不透明 bearer token 的理由：

1. **无新增依赖**：不引入 `pyjwt` / `python-jose` / `passlib` / `bcrypt`。
2. **可真实撤销**：JWT 天然难以即时吊销；本方案在 `auth_sessions` 中记录撤销时间，登出立即生效。
3. **可真实刷新**：刷新时旧 token 立即吊销，新 token 重新入库，减少重放窗口。
4. **迁移路径清晰**：登录端点与用户投影保持稳定，后续可在不改变前端契约的前提下替换为 JWT/OIDC。
5. **密码哈希使用标准库 scrypt**：参数写入 digest，便于未来升级迭代。

---

## 3. 数据模型与迁移

### 3.1 表结构

| 表 | 主要列 | 说明 |
| --- | --- | --- |
| `departments` | `id`, `code`, `name`, `parent_id`, `path`, `created_at` | 组织单元；`code` 唯一 |
| `users` | `id`, `username`, `email`, `password_hash`, `display_name`, `department_id`, `status`, `is_superuser`, `created_at`, `last_login_at` | `username` / `email` 唯一 |
| `roles` | `id`, `code`, `name`, `description`, `is_system` | `code` 唯一 |
| `permissions` | `id`, `code`, `resource`, `action`, `description` | `code` 唯一，形如 `audit:read` |
| `role_permissions` | `role_id`, `permission_id` | 复合主键，级联删除 |
| `user_roles` | `user_id`, `role_id` | 复合主键，级联删除 |
| `auth_sessions` | `id`, `user_id`, `token_hash`, `expires_at`, `revoked_at`, `created_at` | `token_hash` 唯一，`user_id` 建索引 |

### 3.2 Alembic

`alembic/versions/0004_auth_rbac_foundation.py`

- `down_revision = "0003_tool_audit_persistence"`
- `upgrade()` 创建 7 张表与 `ix_auth_sessions_user_id`
- `downgrade()` 反向删除
- `python -m alembic check` 无模型差异

---

## 4. 密码与 Token 原语

### 4.1 密码

`src/auth/security.py`

- `hash_password()`：16 字节随机 salt，`scrypt(N=2^14, r=8, p=1, dklen=32)`。
- 存储格式：`scrypt$N$r$p$salt$digest`，salt 与参数随哈希保存。
- `verify_password()`：解析参数后重算，`hmac.compare_digest` 常量时间比较。
- 格式错误、算法不符直接拒绝，不抛异常。

### 4.2 Token

- `new_token()`：`secrets.token_urlsafe(32)`。
- `hash_token()`：SHA-256 十六进制，入库前哈希。
- 原始 token 只在登录 / 刷新响应中返回一次。

---

## 5. 服务层

`src/auth/service.py` 复用进程级 `session_scope()`，与 Task / Report / Audit 共享同一 PostgreSQL 配置。

| 函数 | 行为 |
| --- | --- |
| `authenticate` | 校验用户存在、状态 `active`、密码正确；更新 `last_login_at` |
| `create_session` | 生成 token，写入哈希与过期时间；TTL 最小 1 分钟 |
| `resolve_token` | 校验哈希、未撤销、未过期、用户仍为 `active`；返回用户投影 |
| `revoke_token` | 标记 `revoked_at`；重复调用返回 `False` |
| `revoke_user_sessions` | 撤销某用户全部活跃会话 |
| `refresh_session` | 校验旧 token → 吊销旧 token → 创建新 token |
| `ensure_department` | 按 `code` 幂等创建部门，`path=/code` |
| `ensure_user` | 幂等创建用户、绑定部门与角色 |
| `seed_defaults` | 幂等创建权限 / 角色；可选创建管理员 |

### 5.1 内置权限与角色

| 权限 | 含义 |
| --- | --- |
| `tasks:read` | 读取任务历史 |
| `tasks:write` | 提交任务 |
| `reports:read` | 读取 / 下载报告 |
| `audit:read` | 读取工具审计账本 |
| `admin:users` | 用户与角色管理（预留） |

| 角色 | 权限 |
| --- | --- |
| `admin` | 全部权限 + `is_superuser` |
| `auditor` | `tasks:read`、`reports:read`、`audit:read` |
| `employee` | `tasks:read`、`tasks:write`、`reports:read` |

### 5.2 用户投影

`/api/auth/me` 返回：

```json
{
  "id": "...",
  "username": "alice",
  "email": "alice@example.com",
  "display_name": "Alice",
  "department_id": null,
  "status": "active",
  "is_superuser": false,
  "roles": ["auditor"],
  "permissions": ["audit:read", "reports:read", "tasks:read"]
}
```

不包含 `password_hash`、token 或任何数据库内部字段。

---

## 6. 强制模式与权限依赖

`src/auth/dependencies.py`

### 6.1 `EAE_AUTH_MODE`

| 模式 | 匿名 `/api/*` | 有效 token | 无效 / 过期 token |
| --- | --- | --- | --- |
| `off` | 允许（旧行为） | 可解析，`/me` 等可用 | 视为匿名；`/me` / `logout` 返回 401 |
| `optional` | 允许 | 校验权限 | 视为匿名；受权限保护路由按匿名处理 |
| `required` | 401 | 校验权限 | 401 |

`/health`、`/docs`、`/redoc`、`/openapi.json` 不在 `/api` 前缀下，始终可达。
`/api/auth/login` 与 `/api/auth/refresh` 不挂全局鉴权依赖。

### 6.2 依赖

| 依赖 | 用途 |
| --- | --- |
| `get_current_user` | 解析 `Authorization: Bearer`，失败不抛 500 |
| `require_authenticated` | 仅在 `required` 模式拒绝匿名 |
| `require_user` | 始终要求有效 token（`/me`、`/logout`） |
| `require_permission(code)` | 超级用户放行；普通用户缺权限返回 403；`required` 匿名返回 401 |

### 6.3 全局接线

`src/api/main.py` 为现有 8 个业务路由器统一挂载 `Depends(require_authenticated)`，auth 路由器单独挂载。这样默认 `off` 行为完全不变，`required` 时自动覆盖旧 API。

`src/api/routes/audit.py` 的两个查询端点额外挂载 `require_permission("audit:read")`：

- `admin` 超级用户始终可读。
- `auditor` 角色可读。
- `employee` 在 `optional` / `required` 且已登录时返回 403。
- 匿名在 `off` / `optional` 下保持旧行为。

---

## 7. 新增 API

### 7.1 `POST /api/auth/login`

请求：

```json
{"username": "admin", "password": "..."}
```

成功 200：

```json
{
  "access_token": "opaque-token",
  "token_type": "bearer",
  "expires_at": "2026-12-08T13:00:00Z",
  "user": {"username": "admin", "roles": ["admin"], "permissions": ["..."]}
}
```

失败：凭据错误 401；数据库不可用 503。

### 7.2 `GET /api/auth/me`

需要 `Authorization: Bearer <token>`；无效 / 过期 401。

### 7.3 `POST /api/auth/refresh`

需要旧 token；成功返回新 token 和用户投影，旧 token 立即失效。无效 / 过期 / 已登出 401。

### 7.4 `POST /api/auth/logout`

需要有效 token；返回 `{"revoked": true}`，重复调用返回 `{"revoked": false}`。

---

## 8. 种子 CLI

```bash
export EAE_ADMIN_USERNAME=admin
export EAE_ADMIN_PASSWORD='<local-password>'   # 不要提交
export EAE_ADMIN_EMAIL=admin@example.com
python -m src.auth.seed
```

行为：

1. 幂等创建 5 个权限、3 个角色与角色权限映射。
2. 同时设置用户名和密码时创建 / 更新管理员，并赋予 `admin` 角色与 `is_superuser`。
3. 仅设置其中一个时打印错误并跳过管理员创建，不写入半成品账号。
4. 输出只包含数量，不打印密码。
5. 数据库不可用时返回非零退出码。

---

## 9. 改动清单

### 9.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/auth/__init__.py` | 包入口，导出密码 / token 原语 |
| `src/auth/security.py` | scrypt 密码哈希、随机 token、SHA-256 |
| `src/auth/service.py` | 认证、会话、RBAC 种子与用户投影 |
| `src/auth/dependencies.py` | FastAPI 鉴权 / 权限依赖 |
| `src/auth/seed.py` | 开发种子 CLI |
| `src/api/routes/auth.py` | 4 个 auth 端点 |
| `alembic/versions/0004_auth_rbac_foundation.py` | 7 张表迁移 |
| `tests/unit/test_auth_security.py` | 38 条 hermetic 单测 |
| `tests/integration/test_auth_rbac.py` | 15 条真实 PostgreSQL 集成测试 |
| `docs/upgrade/PHASE1_6_REPORT.md` | 本报告 |

### 9.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/db/models.py` | 新增 7 个 auth / RBAC 模型 |
| `src/db/__init__.py` | 导出新模型 |
| `src/core/config_loader.py` | 新增 `AuthSettings` 与 `Settings.auth` |
| `config/settings.yaml` | 新增 `auth.mode` / `auth.access_ttl_minutes` |
| `.env.example` | 新增 `EAE_AUTH_MODE`、TTL、`EAE_ADMIN_*` |
| `src/api/main.py` | 注册 auth 路由；现有路由挂全局鉴权依赖 |
| `src/api/routes/audit.py` | `/api/audit*` 增加 `audit:read` |
| `README.md` | 新增 Auth / RBAC 启用与安全说明 |
| `tests/integration/test_postgres_infra.py` | head 断言更新为 `0004` |
| `tests/integration/test_task_report_persistence.py` | 迁移断言扩展 auth 表 |

### 9.3 未修改

- LangGraph 图结构、节点、SSE 事件类型与顺序。
- 现有 `/api/tasks`、`/api/reports`、`/api/chat*` 契约。
- 现有内存存储与 PostgreSQL Task / Report / Audit 后端。
- 未新增第三方依赖。

---

## 10. 验证结果

### 10.1 单元测试

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**704 passed**（Phase 1.5 基线 666 + Phase 1.6 新增 38），1 条第三方 LangGraph 弃用警告。

覆盖：

- scrypt 哈希 / 验证 / 错误密码 / 格式错误 / 随机 salt。
- token 唯一性、哈希稳定性、长度。
- `AuthSettings` 默认值、环境覆盖、非法值回退、TTL。
- `Authorization` 头解析。
- `off` / `optional` / `required` 三种模式的匿名与权限矩阵。
- 登录成功 / 失败 / 数据库 503。
- `/me`、`/refresh`、`/logout` 的成功与 401。
- `audit:read` 403 与超级用户放行。

### 10.2 API / SSE 冒烟

```powershell
python -m pytest tests/unit/test_phase6_api_routes.py tests/unit/test_phase6_sse.py tests/unit/test_phase6_stream_evidence.py -q
```

结果：**43 passed**。

### 10.3 真实 PostgreSQL 集成

```powershell
$env:POSTGRES_INTEGRATION='1'
$env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'
$env:POSTGRES_USER='eae'
$env:POSTGRES_PASSWORD='<本地测试密码>'
python -m pytest tests/integration/test_postgres_infra.py tests/integration/test_task_report_persistence.py tests/integration/test_auth_rbac.py -q
```

结果：**41 passed**（Phase 1.1 基础设施 9 + Phase 1.2/1.4 17 + Phase 1.6 新增 15）。

Phase 1.6 集成覆盖：

1. 7 张 auth 表的列与索引 / 唯一约束。
2. 降级到 `0003` 删除 auth 表，再升级恢复。
3. 种子幂等：5 权限、3 角色、管理员只创建一次。
4. 密码哈希不含明文，`verify_password` 正确。
5. `ensure_user` 角色绑定幂等、部门 `path` 正确。
6. 登录成功 / 密码错误 / 用户不存在 / 用户禁用。
7. 会话创建、解析、哈希入库、撤销、刷新轮换。
8. 过期 token 拒绝。
9. 全局登出撤销全部会话。
10. API 登录 → `/me` → `/audit` → 刷新 → 旧 token 401 → 登出 → 新 token 401。
11. `employee` 登录后 `/api/audit` 403。
12. `required` 模式匿名 `/api/*` 401，登录后可访问。
13. 未知用户登录 401、未知 refresh token 401。

### 10.4 静态检查

```powershell
python -m ruff check src tests alembic
```

结果：**All checks passed!**

### 10.5 Alembic

```text
python -m alembic current
0004_auth_rbac_foundation (head)

python -m alembic check
No new upgrade operations detected.
```

### 10.6 种子 CLI

```text
$ python -m src.auth.seed
auth seed ok: permissions=5 roles=3 admin_created=1

$ python -m src.auth.seed
auth seed ok: permissions=5 roles=3 admin_created=1
```

幂等性已实测。

---

## 11. 兼容性、安全与限制

### 11.1 兼容性核对

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 默认 `EAE_AUTH_MODE=off` | 单测 `/api/tasks`、`/api/audit` 匿名 200 | 通过 |
| 现有 API URL / 响应 | 未改动 | 通过 |
| SSE 事件语义 | 43 条冒烟 | 通过 |
| Task / Report / Audit 后端 | 41 条真实 PG 集成 | 通过 |
| Alembic 旧迁移 | `0001`–`0003` 未修改 | 通过 |
| 新增依赖 | 无 | 通过 |
| 真实密码入库 | `password_hash` 为 scrypt；仓库无明文 | 通过 |

### 11.2 安全要点

- 密码只从请求体读取，哈希后入库；日志不打印密码。
- 数据库只保存 token 的 SHA-256，不保存原始 token。
- 登出与刷新在服务端真实撤销，不依赖客户端删除。
- `password_hash` 与 `token_hash` 不出现在任何 API 响应。
- 数据库错误返回 503，且不包含 DSN / 密码（复用既有 `DatabaseError` 安全错误处理）。
- `required` 模式默认保护全部旧 API，避免“只保护新接口”的假安全。

### 11.3 遗留问题与限制

1. **无部门数据隔离**：Task / Report / Audit 尚无 `owner_id` / `department_id`，任何有权限的用户都能看到全部数据。
2. **无用户管理 API**：当前只能通过 `ensure_user` / CLI 管理用户，未提供后台页面。
3. **无密码重置 / 改密**：`ensure_user` 对已存在用户不会更新密码。
4. **无 JWT / OIDC**：不透明 token 适合单服务；多服务 / 单点登录需后续替换。
5. **无 refresh token 分离**：刷新与访问使用同一类 token，TTL 由 `EAE_AUTH_ACCESS_TTL_MINUTES` 控制。
6. **无速率限制 / 锁定**：登录失败未做限流或账户锁定，存在暴力猜测风险。
7. **无 HTTPS 强制**：token 通过明文 HTTP 传输的风险由部署层负责。
8. **无 token 自动清理**：过期 / 撤销会话行不会自动删除，需要定期归档。
9. **`optional` 模式不拒绝匿名**：这是为了兼容旧前端；生产建议使用 `required`。
10. **前端未接入**：登录页、token 存储、401 跳转仍属后续阶段。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入下一阶段的条件。**

理由：

- 认证 / RBAC 表、迁移、种子在真实 PostgreSQL 16.16 上完整验证。
- 登录、失败、刷新、登出、过期、角色 403、`required` 401 都有真实数据库与 API 测试。
- 默认 `off` 保持旧行为，704 条单测、41 条 PG 集成、43 条 API/SSE 冒烟全部通过。
- 未引入新依赖，未修改 LangGraph、SSE 或既有持久化契约。

### 12.2 下一阶段建议

1. **数据隔离**：为 Task / Report / Audit 增加 `owner_id` / `department_id`，在 repository 与 API 双层过滤。
2. **用户 / 角色管理 API**：管理员创建用户、分配角色、重置密码。
3. **前端登录**：`/login`、token 存储、401 自动刷新 / 跳转。
4. **登录防护**：失败限流、账户锁定、审计登录事件。
5. **OIDC / JWT**：在不改变现有登录响应的前提下接入企业身份源。
6. **会话清理**：定期删除过期 / 撤销会话，增加 `last_seen_at`。

### 12.3 停止点

按用户指示，本阶段完成后不再等待确认，直接进入下一阶段。
