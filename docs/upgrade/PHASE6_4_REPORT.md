# Phase 6.4 限流 / 审计哈希链 / 敏感配置加密引用 交付报告

- 交付日期：2026-12-13
- 交付范围：API 限流中间件、审计台账哈希链（模型 + 迁移 0010 + 校验 API）、`secret://` / `enc://` 配置引用、配置与单测 / 集成测试
- 明确不包含：Evaluation Center 任务化（6.5）、完整安全测试矩阵（6.6）、外部 KMS / Vault 集成
- 基线提交：`60bb39b`（`feat: Phase 6.3 unified PII redaction`）
- 工作分支：`main`
- 结论先行：**在不删除任何既有 API 字段、不改动 SSE 事件顺序、不新增强制依赖的前提下，补齐三项 Phase 6 安全能力。限流默认关闭（429 属于可观察行为变化），审计链只在写入时追加、旧行保持原样，加密引用只处理显式 scheme，既有的 `${VAR}` / `${VAR:-default}` 行为逐字节不变。**

---

## 1. 阶段目标与范围

### 1.1 来源

`docs/upgrade/AUDIT_AND_PLAN.md` 的 Phase 6「安全加固 / Evaluation Center」交付项：

> 限流、审计哈希链、敏感配置加密引用。

6.2 完成 Prompt Injection 防护，6.3 完成统一 PII 脱敏。6.4 处理剩余三项审计能力：

- 当前没有任何 API 限流，昂贵的 `/api/chat` 与共享模型预算可被单个客户端耗尽；
- `audit_logs` 只有行内容，没有防篡改证据，无法判断一条审计记录是否被改过或删过；
- 配置只支持 `${VAR}` 占位符，凭据必须明文放在环境变量里，且拼写错误会静默变成空字符串。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 限流 | `src/api/rate_limit.py`：令牌桶、ASGI 中间件、429 + `Retry-After` / `X-RateLimit-*` |
| 审计链 | `src/core/audit_chain.py`：规范化 payload、SHA-256 链接、`verify_chain` |
| 持久化 | `audit_logs.prev_hash` / `record_hash`；迁移 `0010_audit_hash_chain` |
| 校验 API | `GET /api/audit/verify`（`audit:read`） |
| 配置引用 | `src/core/secret_refs.py` + `config_loader._resolve_env` 集成 |
| 配置 | `rate_limit` 段、`.env.example` 新变量、`settings.yaml` 头部说明 |
| 测试 | 53 条新单测；全量 1063 条单测；73 条真实 PostgreSQL 集成 |

### 1.3 本阶段明确不做

- 不引入 Redis / 网关级限流：当前部署是单进程 `uvicorn`，进程内令牌桶足够，且避免新增基础设施依赖。
- 不做审计行重写 / 回填：升级前的行没有哈希，标记为 `legacy` 而不是伪造历史。
- 不引入 KMS / Vault：`secret://env` 与 `secret://file` 覆盖现有部署；`enc://` 用本地密钥，避免网络依赖。
- 不改变 `/api/audit` 列表 / 详情响应字段；链字段仅通过校验接口输出。
- 不修改 PII 策略、SQL 策略、Prompt 边界与 LangGraph 架构。

---

## 2. 审计：现状与缺口

| 能力 | 6.3 结束时 | 缺口 |
| --- | --- | --- |
| API 限流 | 无 | `/api/chat` 单次运行整条流水线；模型预算可被单客户端刷穿 |
| 审计完整性 | `audit_logs` 只有业务字段 | 直接改库或删行无法发现 |
| 审计读取 | 列表 / 详情 | 没有「整链是否可信」的查询入口 |
| 配置密钥 | `${VAR}` / `${VAR:-default}` | 明文在环境变量；缺失变量静默为空；无文件 / 加密引用 |
| 迁移链 | `0001` → `0009` | 缺少哈希列 |

关键判断：

- **限流必须是可配置的。** 一旦默认返回 429，就是既有调用方的破坏性变更；因此机制本身完整可用，默认关闭。
- **哈希链只能保护「写入之后」的内容。** 6.3 已经在入库前脱敏，链哈希针对持久化投影，既保护 API 提供的字节，也不把原始行拉回审计表。
- **加密引用不能依赖强制新依赖。** `cryptography` 已在运行环境安装但未在 `pyproject.toml` 声明；`enc://` 采用惰性导入，不用它的部署零影响。

---

## 3. 设计选择（限流）

### 3.1 令牌桶而非固定窗口

固定窗口在边界处允许两倍突发。令牌桶按 `requests / window_seconds` 匀速回填，容量默认等于 `requests`，`burst` 可单独放大，且能直接给出精确的 `Retry-After`。

### 3.2 纯 ASGI 中间件

`BaseHTTPMiddleware` 会重新包装响应，对 `StreamingResponse`（`/api/chat/stream`）有已知副作用。本中间件只检查 `scope`：

1. 非 `http`、`OPTIONS`、豁免路径直接放行；
2. 超限时直接返回 `JSONResponse(429)`；
3. 放行时仅对 `http.response.start` 追加三个信息头，不触碰 body / 流。

中间件在 CORS **之前**注册，因此 CORS 保持最外层，429 也带浏览器所需头。

### 3.3 客户端标识

- 有 `Authorization: Bearer …`：按 token 的 SHA-256 前 32 位分桶（不存明文 token）；
- 否则按客户端 IP；`RATE_LIMIT_TRUST_FORWARDED_FOR=true` 时才采信 `X-Forwarded-For` 第一段。

不使用登录用户 ID：中间件运行在依赖注入之前，拿不到 `CurrentUser`，且认证模式下 token 已是稳定标识。

### 3.4 默认关闭与豁免

`enabled` 默认 `false`。启用后默认只覆盖 `/api`，豁免 `/health`、`/docs`、`/openapi.json`、`/redoc`、`/api/auth`，避免健康检查与登录入口被误伤。

---

## 4. 设计选择（审计哈希链）

### 4.1 规范化与链接

```
canonical(record) = json.dumps(12 个持久化字段, sort_keys=True, separators=(",", ":"))
record_hash       = sha256(prev_hash + "\n" + canonical(record)).hexdigest()
```

参与哈希的字段：`id / department_id / request_id / question / tool / ok / error / evidence_ref / duration_ms / audit_id / input / created_at`。

排除：

- `seq`：PostgreSQL 在插入时生成，路由构行时还不知道；
- `prev_hash` / `record_hash`：输出，不是输入。

`created_at` 统一渲染为 API 的 `YYYY-MM-DDTHH:MM:SSZ`，因此内存与 PostgreSQL 得到同一摘要。

### 4.2 写入顺序

- **内存**：路由先分配 `seq`，再按顺序链接，最后写入字典；下一个批次从当前最大 `seq` 的哈希继续。
- **PostgreSQL**：`add_many` 查询最新 `record_hash` 作为链头，对批次内新行逐条计算；同一事务内的后续行使用本地缓存，不重复查询。

### 4.3 旧行与裁剪

- 迁移把两列设为 **nullable**：升级前的行保持 `NULL`，`verify_chain` 将其计入 `legacy` 并跳过；不会重写历史。
- `prune(max_rows)` 删除最旧行后，链仍然连续，只是无法追到 genesis，校验返回 `anchored=false` 而不是 `ok=false`。
- 已存在行的更新保留原始 `prev_hash` / `record_hash`（审计行实际不可变），避免破坏后续链接。

### 4.4 校验 API

`GET /api/audit/verify`（`audit:read`）：

```json
{
  "ok": true,
  "count": 3,
  "chained": 3,
  "legacy": 0,
  "head": "…64 hex…",
  "anchored": true,
  "broken_at": null,
  "reason": null
}
```

- `ok=false` 时 `broken_at` 指向首个不一致的 `id`，`reason` 区分「内容被改」与「链接被改」；
- PostgreSQL 读取失败时回退内存台账，与列表 / 详情路由的降级策略一致。

---

## 5. 设计选择（敏感配置加密引用）

### 5.1 三种 scheme

| 引用 | 语义 | 失败行为 |
| --- | --- | --- |
| `secret://env/NAME` | 读取必需环境变量 | 变量未设置 → `ConfigError` |
| `secret://file/PATH` | 读取文件（相对项目根或绝对路径），去掉行尾换行 | 文件不可读 → `ConfigError` |
| `enc://<fernet-token>` | 用 `EAE_CONFIG_KEY` / `EAE_CONFIG_KEY_FILE` 解密 | 缺密钥 / 错误密钥 → `ConfigError` |

### 5.2 与 `${VAR}` 的关系

`_resolve_env` 先做原有的占位符替换，再检查结果是否以 scheme 开头。普通字符串与 `${VAR:-default}` 完全走旧路径，不改变任何既有部署。

### 5.3 失败必须显式

`${VAR:-}` 的静默空值是历史行为，保持不动；新 scheme 的语义是「这里必须有值」，所以缺失直接抛 `ConfigError`，让配置在启动时失败，而不是在第一次调用外部服务时返回 401。

### 5.4 加密实现

- Fernet（AES-CBC + HMAC）来自 `cryptography`，**惰性导入**；不使用 `enc://` 的部署不会触发导入。
- 错误信息只包含变量名 / 路径，不包含 token 或明文。
- 提供 CLI：

```text
python -m src.core.secret_refs keygen
python -m src.core.secret_refs encrypt '<value>'
```

---

## 6. 模块 API

### 6.1 `src/api/rate_limit.py`

| 名称 | 作用 |
| --- | --- |
| `RateLimitPolicy` | 不可变策略：开关、请求数、窗口、burst、key、路径 |
| `policy_from_settings()` | 从 `rate_limit` 配置构造策略 |
| `RateLimiter` | 线程安全令牌桶映射；`check(key)` 返回 `RateLimitDecision` |
| `RateLimitMiddleware` | 纯 ASGI 中间件；超限短路，放行时追加信息头 |
| `install_rate_limit(app)` | 仅在启用时注册中间件；配置异常回退为关闭 |

### 6.2 `src/core/audit_chain.py`

| 名称 | 作用 |
| --- | --- |
| `GENESIS_PREV_HASH` | 首行 `prev_hash`（64 个 `0`） |
| `canonical_payload()` | 12 字段的确定性 JSON |
| `compute_record_hash()` | `sha256(prev + "\n" + payload)` |
| `link_record()` | 返回 `(prev_hash, record_hash)` |
| `verify_chain()` | 只读校验；返回 `AuditChainVerification` |

### 6.3 `src/core/secret_refs.py`

| 名称 | 作用 |
| --- | --- |
| `resolve_secret_reference()` | 解析 `secret://` / `enc://`，其余原样返回 |
| `encrypt_secret()` / `decrypt_secret()` | Fernet 加解密 |
| `generate_key()` | 生成 `EAE_CONFIG_KEY` |
| `is_secret_reference()` | 判断是否为本阶段 scheme |

---

## 7. 接入点与改动

| 文件 | 改动 |
| --- | --- |
| `src/api/main.py` | `create_app()` 中 `install_rate_limit(app)`，置于 CORS 之前 |
| `src/api/routes/audit.py` | 内存行计算链哈希；新增 `verify_audit_chain()` 与 `GET /api/audit/verify`；列表 / 详情不暴露链字段 |
| `src/db/models.py` | `AuditRecord` 新增 `prev_hash` / `record_hash`（nullable） |
| `src/db/repositories/audit_repository.py` | `add_many` 链接新行；新增 `chain_records()`（升序、含链字段） |
| `alembic/versions/0010_audit_hash_chain.py` | 新增两列，可降级 |
| `src/core/config_loader.py` | 新增 `RateLimitSettings` / `Settings.rate_limit`；`_resolve_env` 解析 secret scheme |
| `src/core/secret_refs.py` | 新增模块 + CLI |
| `config/settings.yaml` | `rate_limit` 段；头部说明三种引用 |
| `.env.example` | 限流变量与 `EAE_CONFIG_KEY` / `EAE_CONFIG_KEY_FILE` |
| `tests/unit/test_rate_limit.py` | 19 条：策略、桶、中间件、路径 / 键、服务级 429 |
| `tests/unit/test_audit_chain.py` | 16 条：原语、内存链、校验 API、篡改检测 |
| `tests/unit/test_secret_refs.py` | 18 条：三种 scheme、错误路径、加载器集成 |
| `tests/integration/test_task_report_persistence.py` | 新增链校验 / SQL 篡改 / 裁剪 / 路由校验 4 条；列集合断言更新 |

### 7.1 兼容性检查

- `/api/audit` 与 `/api/audit/{id}` 的响应字段不变（链字段在投影中剔除）。
- 新路由 `/api/audit/verify` 声明在 `/{audit_pk}` 之前，不会被详情路由吞掉；已有测试覆盖 404 行为。
- 限流关闭时不注册中间件，响应头 / 状态码与 6.3 完全一致。
- `${VAR}` 占位符、默认值、空值回退全部保持原行为。

---

## 8. 配置

```yaml
rate_limit:
  enabled: ${RATE_LIMIT_ENABLED:-false}
  requests: ${RATE_LIMIT_REQUESTS:-120}
  window_seconds: ${RATE_LIMIT_WINDOW_SECONDS:-60}
  burst: ${RATE_LIMIT_BURST:-0}                  # 0 = same as requests
  key_by: ${RATE_LIMIT_KEY_BY:-token}            # token | ip
  include_paths: ${RATE_LIMIT_INCLUDE_PATHS:-/api}
  exclude_paths: ${RATE_LIMIT_EXCLUDE_PATHS:-/health,/docs,/openapi.json,/redoc,/api/auth}
  trust_forwarded_for: ${RATE_LIMIT_TRUST_FORWARDED_FOR:-false}
```

`.env.example` 同步 `RATE_LIMIT_*` 与 `EAE_CONFIG_KEY` / `EAE_CONFIG_KEY_FILE`。

示例：

```yaml
object_storage:
  secret_key: secret://env/MINIO_SECRET_KEY
```

```bash
python -m src.core.secret_refs keygen          # 生成 EAE_CONFIG_KEY
python -m src.core.secret_refs encrypt 's3cr3t'
# enc://gAAAAA...
```

---

## 9. 行为样例

### 9.1 限流

| 场景 | 结果 |
| --- | --- |
| `requests=2`，第 1 / 2 次 `GET /api/audit` | `200`，`X-RateLimit-Remaining: 1 / 0` |
| 第 3 次 | `429`，`{"detail":"rate limit exceeded"}`，`Retry-After: 30` |
| `/docs`、`/health`、`OPTIONS` | 不计数 |
| 两个不同 Bearer token | 各自独立桶 |
| `key_by=ip` | 不同 token 共用 IP 桶 |

### 9.2 审计链

| 操作 | 校验结果 |
| --- | --- |
| 正常写入 3 行 | `ok=true`，`chained=3`，`anchored=true` |
| 直接 SQL 改 `question` | `ok=false`，`broken_at=<id>`，`reason` 指内容不一致 |
| 改中间行 `prev_hash` | `ok=false`，`reason` 指链接不一致 |
| 裁剪最旧行 | `ok=true`，`anchored=false` |
| 升级前旧行 | 计入 `legacy`，不判为损坏 |

### 9.3 配置引用

| 配置 | 结果 |
| --- | --- |
| `secret://env/PRESENT` | 返回环境变量值 |
| `secret://env/ABSENT` | 启动时 `ConfigError`（不静默为空） |
| `secret://file/tmp/secret.txt` | 返回文件内容（去掉行尾换行） |
| `enc://…` + 正确 `EAE_CONFIG_KEY` | 返回明文 |
| `enc://…` + 错误密钥 | `ConfigError`，错误信息不含 token |
| `${VAR:-default}` | 与 6.3 完全一致 |

---

## 10. 安全与隐私

- 限流键只保存 token 的 SHA-256 前缀，不保存原始凭据。
- 审计链哈希的是已经过 6.3 脱敏的持久化投影，不新增原始 PII 存储。
- 校验接口只返回摘要 / 状态，不返回行内容；权限沿用 `audit:read`。
- 配置引用错误信息不包含秘密值；加密 token 不会进入日志。
- `secret://file` 允许绝对路径，部署方需自行保证文件权限；文档明确这一点。
- 进程内限流不是分布式配额：多 worker / 多实例时每个进程独立计数，已知限制见第 11 章。

---

## 11. 已知限制

- **限流是进程内的**：多 worker 时总配额约为 `worker 数 × requests`；需要全局配额时应前移到网关或引入共享存储。
- `Retry-After` 基于令牌回填时间，是保守估计；客户端仍应处理重复 429。
- 限流键在认证关闭时退化为 IP；NAT 后的多个用户会共享桶。
- 审计链保护的是**写入之后**的行；拥有数据库写权限的攻击者可以整段重写并重算哈希（没有外部锚点 / 签名）。要防内部人抵赖，需要把 `head` 定期写入外部不可变存储，本阶段未做。
- 升级前的审计行不参与链校验（`legacy`），其完整性无法事后补证。
- `enc://` 的密钥轮换需要重新加密所有引用；本阶段未提供自动轮换。
- `cryptography` 未加入 `pyproject.toml`：仅 `enc://` 路径惰性导入，未安装时给出可操作的 `ConfigError`。若要把加密引用作为默认部署能力，建议在后续阶段显式声明依赖。
- MinIO / Milvus 的真实集成仍受本地环境限制（与 6.1–6.3 相同），不影响本阶段交付。

---

## 12. 结论与交付清单

Phase 6.4 补齐了 Phase 6 安全清单的最后三项工程能力：可选的 API 限流、可验证的审计哈希链、显式的敏感配置引用。三者都以「默认不改变旧行为」为前提：限流默认关闭、旧审计行不重写、既有占位符语义不变。

验证结果：

```text
python -m ruff check src tests alembic
All checks passed!

python -m pytest tests/unit -q
1063 passed, 1 warning

# 真实 PostgreSQL（eae-postgres / eae_test）
python -m pytest <7 个集成文件> -q
73 passed, 2 warnings

python -m alembic check
No new upgrade operations detected.

alembic downgrade -1 → 列消失 → alembic upgrade head → 列恢复
```

交付清单：

- [x] 令牌桶限流、ASGI 中间件、429 / `Retry-After` / `X-RateLimit-*`
- [x] 限流配置段与 `.env.example`，默认关闭、可豁免路径
- [x] 审计 `prev_hash` / `record_hash`、迁移 `0010`、仓储链式计算
- [x] `GET /api/audit/verify` 校验接口与篡改定位
- [x] `secret://env` / `secret://file` / `enc://` 配置引用与 CLI
- [x] 53 条新单测；全量 1063 条通过；ruff 通过
- [x] 73 条真实 PostgreSQL 集成通过；迁移升级 / 降级验证；`alembic check` 无漂移
- [x] 本报告与 README 更新
