# Phase 6.3 统一 PII 脱敏 交付报告

- 交付日期：2026-12-13
- 交付范围：`src/core/pii_redaction.py`、日志过滤器、chat / SSE / 任务历史 / 审计 / Trace / 知识库 / 报告与下载的统一脱敏接入、配置与单测
- 明确不包含：限流 / 审计哈希链 / 配置加密（6.4）、Evaluation Center 任务化（6.5）、完整安全测试矩阵（6.6）
- 基线提交：`1333917`（`feat: Phase 6.2 prompt injection defenses`）
- 工作分支：`main`
- 结论先行：**在不改变既有 API 字段、SSE 事件顺序和响应结构的前提下，把「邮箱 / 手机号 / 身份证 / 银行卡 / IPv4 / 凭据键」的脱敏收敛为一份默认启用的策略，并接入日志、聊天响应、SSE、任务历史、审计、Trace、知识库原文、报告生成与下载。`PII_REDACTION_ENABLED=false` 可完整回退。**

---

## 1. 阶段目标与范围

### 1.1 来源

`docs/upgrade/AUDIT_AND_PLAN.md` 的 Enterprise Security 目标要求：

> 登录、JWT/OIDC、RBAC、部门数据隔离、Tool Permission、PII 脱敏、Prompt Injection 防护、持久审计。

6.2 已完成 Prompt Injection 防护。6.3 处理 PII 脱敏：此前的脱敏是**局部且字段级**的——

- `src/api/redaction.py` 会丢弃 SQL `rows` 和完整 RAG 正文，但保留下来的预览、`source_ref`、答案文本、任务问题仍可能含邮箱 / 手机号；
- MCP 与 Skill 审计只按 key 名屏蔽 `password` / `token`，不处理值里的 PII；
- 报告 Markdown 直接拼接问题、答案和证据内容；
- 日志没有任何统一脱敏；
- Task / Audit / Trace 持久化的是原始问题与错误文本。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 核心模块 | `src/core/pii_redaction.py`：策略、文本模式、递归脱敏、日志过滤器 |
| 匹配类型 | 邮箱、大陆手机号、18 位身份证（校验位）、银行卡（Luhn）、IPv4 |
| 敏感键 | `password` / `passwd` / `secret` / `token` / `api_key` / `authorization` / `credential` / `private_key` / `access_key` |
| 日志 | `PIIRedactionFilter` 安装到 `eae.*` / `uvicorn` 日志器与 handler |
| 输出路径 | chat、SSE、任务历史、审计台账、Trace、知识库原文、报告与下载 |
| 配置 | `config/settings.yaml` / `.env.example` 新增 `pii_redaction` |
| 测试 | 28 条新单测；全量 1010 条单测通过 |

### 1.3 本阶段明确不做

- 不做姓名识别：中文姓名没有可靠形态，误伤会直接破坏正常业务答案。
- 不引入第三方 NLP / 正则库：全部基于标准库。
- 不改变 API 字段、状态码、SSE 事件顺序或 report Markdown 章节结构。
- 不修改数据库 Schema，不新增迁移。
- 不替换既有 `strip_raw_content` / `sanitize_evidence` 的披露规则；6.3 在其之后追加 PII 掩码。
- 不做加密、哈希链或外部 DLP 集成（留给 6.4 / 6.6）。

---

## 2. 审计：现有输出路径

| 路径 | 现状 | 缺口 |
| --- | --- | --- |
| `POST /api/chat` | `sanitize_evidence` / `strip_raw_content` 丢弃原始行与全文 | 答案、SQL、`source_ref`、预览未脱敏 |
| `POST /api/chat/stream` | 同上，逐事件投影 | 同上；`task_started.message` 是原始问题 |
| `GET /api/tasks` | 返回 `question` / `answer` 原文 | 历史与数据库都存原文 |
| `GET /api/audit` | 只按 key 屏蔽凭据 | `question` / `error` / `evidence_ref` / input 值未脱敏 |
| `GET /api/trace/*` | 记录 task 与 event data | task / error / event data 未脱敏 |
| `GET /api/knowledge/documents/{id}/content` | 直接返回 Markdown 原文 | 无 PII 策略 |
| `ReportTool` / `/api/reports` | 直接拼接问题、答案、证据 | 存储、对象存储与下载均为原文 |
| 日志 | 无统一配置 | 异常、工具输出、问题可能含 PII |
| MCP / Skill 审计 | key 名屏蔽 | 值里的邮箱 / 手机号未处理 |

关键结论：

- **字段级丢弃不等于 PII 脱敏**：丢掉 `rows` 后，RAG 预览、答案和问题仍可携带手机号或邮箱。
- **报告是导出路径**：`GET /api/reports/{id}/download` 与 MinIO 对象是用户可带走的文件，必须在生成时就脱敏，而不是只在某个 API 响应里。
- **日志是常被忽略的泄漏面**：异常字符串、工具错误、检索来源都可能包含外部文本。

---

## 3. 设计选择

### 3.1 一份策略，多个边界

`PIIPolicy` 是进程级只读策略；`redact_text` 处理字符串，`redact_value` 递归处理 JSON。所有输出路径调用同一策略，而不是各自维护正则。

### 3.2 保守匹配，显式标签

| 类型 | 规则 | 说明 |
| --- | --- | --- |
| 邮箱 | `local@domain.tld` | 常规形态 |
| 手机号 | `1[3-9]` + 9 位 | 只匹配大陆手机号，避免误伤普通 11 位编号 |
| 身份证 | 18 位 + ISO 7064 MOD 11-2 校验 | 无效校验位不脱敏，减少业务编号误伤 |
| 银行卡 | 16–19 位、可带空格/连字符、Luhn 通过 | 非 Luhn 长数字保持原样 |
| IPv4 | 四段 0–255 | 版本号式 `1.2.3.4` 也会被掩码，属可接受代价 |

命中后替换为 `[EMAIL_REDACTED]` / `[PHONE_REDACTED]` / `[ID_CARD_REDACTED]` / `[BANK_CARD_REDACTED]` / `[IP_REDACTED]`。标签本身不含可再次匹配的形态，因此幂等。

### 3.3 敏感键优先

`redact_value` 先检查键名：`password`、`refresh_token`、`x-api-key`、`Authorization` 等直接替换为 `***`，不再尝试正则。这与 6.3 之前 MCP / Skill 审计的行为一致，避免把凭据的一部分留在日志里。

### 3.4 日志过滤器

`logging.Filter` 在记录进入 handler 前执行：

1. `record.getMessage()` 先把 `%s` 参数格式化；
2. 对结果执行 `redact_text`；
3. 若有变化，写回 `record.msg` 并把 `record.args` 置空，避免二次格式化；
4. 若 `exc_text` 已生成，同样脱敏。

`install_log_redaction()` 会同时挂到 `eae.*`、`uvicorn*` 日志器**和它们的 handler**：logger 级 filter 只对直接发往该 logger 的记录生效，子 logger 记录向上传播时不会触发祖先 filter，因此必须逐 logger 安装。重复安装通过 `isinstance` 检查保持幂等。

### 3.5 默认启用、可完整回退

默认 `enabled=true`。设为 `false` 时：

- `redact_text` / `redact_value` 原样返回；
- 日志 filter 直接放行；
- 所有输出与 6.2 完全一致；
- 不需要数据修复或迁移。

---

## 4. 模块 API

`src/core/pii_redaction.py`：

| 函数 / 类型 | 作用 |
| --- | --- |
| `PIIPolicy` | 不可变策略：总开关、各类型开关、日志开关 |
| `policy_from_settings()` | 从 `pii_redaction` 配置构造策略 |
| `get_pii_policy()` / `reset_pii_policy()` | 进程级缓存 / 测试重置 |
| `redact_text(text)` | 掩码字符串中的 PII；非字符串原样返回 |
| `redact_value(value)` | 递归掩码 dict / list，敏感键替换为 `***` |
| `is_sensitive_key(key)` | 判断凭据键（连字符归一为下划线） |
| `PIIRedactionFilter` | 日志消息、参数、异常文本脱敏 |
| `install_log_redaction()` | 幂等安装到应用日志器 |
| `remove_log_redaction()` | 测试 / 显式回退时移除 |

---

## 5. 接入点与改动

| 文件 | 改动 |
| --- | --- |
| `src/api/main.py` | `create_app()` 启动时安装日志过滤器 |
| `src/api/redaction.py` | `strip_raw_content` 对剩余字符串脱敏；新增 `redact_outgoing`；`sanitize_evidence` 末尾统一脱敏 |
| `src/api/routes/chat.py` | 组装完响应后对整份 payload 脱敏，再写报告 / 任务 / 审计 |
| `src/api/routes/chat_stream.py` | `_safe_payload`、`task_started.message`、`completed` 载荷统一脱敏 |
| `src/api/routes/tasks.py` | 写入与读取时脱敏 `question` / `answer` |
| `src/api/routes/audit.py` | 写入与读取时脱敏 `question` / `error` / `evidence_ref` / `input` |
| `src/api/routes/reports.py` | 生成前脱敏问题、答案、证据；`_summary` 与 `_markdown` 读取时兜底 |
| `src/api/routes/knowledge.py` | 文档正文返回前脱敏 |
| `src/tools/report_tool.py` | Markdown 各文本段脱敏（问题 / 答案 / 来源 / 内容） |
| `src/trace/service.py` | 模型调用与工具调用的 task / error / evidence_ref，事件 data 脱敏 |
| `src/mcp/registry.py` | `_redact` 委托统一策略；错误文本脱敏 |
| `src/skills/engine.py` | `_redact` 委托统一策略 |

### 5.1 为什么先投影、再脱敏

`strip_raw_content` 负责「不发送什么字段」，PII 策略负责「发送的字段里遮什么」。顺序不能反：先丢弃原始行与全文，避免无谓地扫描和保留大文本；再对剩余标量做掩码。`redact_outgoing` 只做掩码，不重复丢弃字段，防止把已经安全投影的 `payload.preview` / `content` 再次删掉。

### 5.2 兼容性

- 响应字段、类型、SSE 事件顺序不变；只改变字符串内容。
- 非 PII 文本原样保留，既有 1010 条单测全部通过。
- 报告章节结构不变；长证据仍在 200 字符处截断。
- SQL / RAG / KG / 审批 / 工作流行为不变。

---

## 6. 配置

`config/settings.yaml`：

```yaml
pii_redaction:
  enabled: ${PII_REDACTION_ENABLED:-true}
  redact_email: ${PII_REDACT_EMAIL:-true}
  redact_phone: ${PII_REDACT_PHONE:-true}
  redact_id_card: ${PII_REDACT_ID_CARD:-true}
  redact_bank_card: ${PII_REDACT_BANK_CARD:-true}
  redact_ip: ${PII_REDACT_IP:-true}
  redact_secrets: ${PII_REDACT_SECRETS:-true}
  redact_logs: ${PII_REDACT_LOGS:-true}
```

`.env.example` 同步。布尔字符串（`true` / `false` / `1` / `0`）均可解析；配置加载失败时使用安全默认值（启用），而不是关闭保护。

---

## 7. 脱敏样例

| 输入 | 输出 |
| --- | --- |
| `联系 alice@example.com` | `联系 [EMAIL_REDACTED]` |
| `电话 13812345678` | `电话 [PHONE_REDACTED]` |
| `身份证 11010519491231002X` | `身份证 [ID_CARD_REDACTED]` |
| `卡号 4111 1111 1111 1111` | `卡号 [BANK_CARD_REDACTED]` |
| `服务器 192.168.1.10` | `服务器 [IP_REDACTED]` |
| `流水号 1234567890123456789` | 原样（非 Luhn） |
| `订单号 1234567890` | 原样 |
| `{"password": "p@ss"}` | `{"password": "***"}` |
| `{"x-api-key": "key"}` | `{"x-api-key": "***"}` |

关键性质：

- 标签稳定、幂等；
- 无效身份证 / 非 Luhn 长数字不被误伤；
- 普通业务数字、金额、增长率不受影响；
- 关闭策略后逐字节恢复旧输出。

---

## 8. 安全与隐私

- 日志只保留脱敏后的文本，不新增原始 PII 日志。
- 报告在**生成时**脱敏，因此内存、PostgreSQL、MinIO 与下载文件一致；读取时再做一次兜底，防止历史数据泄漏。
- 任务历史 / 审计 / Trace 在写入时脱敏，读取时再次脱敏，覆盖旧数据。
- 敏感键整值替换，避免部分凭据残留。
- 不引入外部服务，不把待脱敏文本发送到第三方。
- 已知代价：IPv4 掩码会遮住部分调试用的地址；如排障需要，可临时 `PII_REDACT_IP=false`。

---

## 9. 测试与验证

### 9.1 静态检查

```text
python -m ruff check src tests alembic
All checks passed!
```

### 9.2 单元测试

```text
python -m pytest tests/unit -q
1010 passed, 1 warning
```

新增 28 条（`tests/unit/test_pii_redaction.py`）：

- 文本模式：邮箱、手机号、有效 / 无效身份证、Luhn / 非 Luhn 银行卡、IPv4、普通业务文本、禁用策略、幂等；
- 递归结构：敏感键、嵌套 dict / list、禁用策略；
- 日志：消息 + 参数、异常文本、禁用日志策略、重复安装幂等；
- 配置：默认值、字符串解析、运行时缓存；
- 输出路径：chat 证据预览、SSE answer、任务历史、审计台账、报告详情 / 下载、Trace 记录、ReportTool 直接调用。

### 9.3 真实 PostgreSQL 集成

本阶段无数据库迁移，仍按要求回归 7 个集成文件（`eae-postgres`，`127.0.0.1:55432`，数据库 `eae_test`）：

```text
69 passed, 2 warnings
```

`alembic check`：

```text
No new upgrade operations detected.
```

（PowerShell 中 alembic 因 stderr 显示 exit code 1，但输出为「无新迁移」，与既往阶段一致。）

### 9.4 回归重点

- SSE 事件顺序、`completed` 终态、字段集合不变；
- `/api/chat` 脱敏投影契约不变（`rows` / 完整正文仍不下发）；
- 报告章节、下载 Content-Type / Content-Disposition 不变；
- 任务 / 审计 / Trace / 审批 / 工作流持久化不变；
- 既有 982 条单测全部通过。

---

## 10. 已知限制

- 姓名、地址、模糊化证件号不做识别；中文姓名误伤风险高于收益。
- 银行卡仅识别 16–19 位且 Luhn 通过的连续数字；带字母的卡号、脱敏不完整的卡号不会命中。
- 手机号仅覆盖大陆 `1[3-9]` 段；境外号码不处理。
- IPv4 会掩码所有合法四段地址，包括公开 DNS / 版本号式字符串。
- 日志 filter 只覆盖安装时已存在的 `eae.*` / `uvicorn*` 日志器与 handler；运行期动态创建的新 logger 需再次调用 `install_log_redaction()`。
- 异常堆栈中的局部变量、第三方库自行打印的内容不在 filter 控制范围内。
- 未对二进制附件、图片或对象存储中的非 Markdown 内容做扫描。

---

## 11. 回滚方式

1. 设置 `PII_REDACTION_ENABLED=false`，所有脱敏立即变为原样返回；
2. 或回滚各输出路径的 `redact_*` 调用；
3. 核心模块与测试可保留，不影响旧行为；
4. 无数据库迁移、无依赖变更，回滚不需要数据修复。

---

## 12. 结论与交付清单

Phase 6.3 把 PII 脱敏从「个别 API 的字段裁剪」提升为「一份默认启用的输出策略」：日志、聊天响应、SSE、任务历史、审计、Trace、知识库原文、报告生成与下载全部经过同一套保守匹配与敏感键屏蔽，同时保持既有 API、SSE、报告结构与默认业务文本不变。

交付清单：

- [x] `src/core/pii_redaction.py` 策略、文本模式、递归脱敏、日志过滤器
- [x] 日志、chat / SSE、任务、审计、Trace、知识库、报告与下载接入
- [x] `pii_redaction` 配置与 `.env.example`
- [x] 28 条新单测
- [x] 全量 1010 条单测通过，ruff 通过
- [x] 69 条真实 PostgreSQL 集成通过，`alembic check` 无漂移
- [x] 默认启用、可完整回退
- [x] 本报告与 README 更新
