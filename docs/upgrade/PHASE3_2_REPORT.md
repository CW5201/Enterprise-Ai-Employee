# Phase 3.2 内置 Skill 与真实端到端交付报告

- 交付日期：2026-12-10
- 交付范围：四个内置 Skill、真实能力提供者、默认引擎装配、真实 DuckDB / HTTP / SMTP 端到端
- 明确不包含：`/api/skills/*`、前端 Skill Center、Phase 4 持久化审批队列
- 基线提交：Phase 3.1 核心（本报告与 3.1 同批提交）
- 工作分支：`main`
- 结论先行：**四个内置 Skill 全部通过真实基础设施端到端验证：SQL / 分析 / 图表 / 报告直接读真实 DuckDB WWI 数据；任务与日历走真实本地 HTTP 服务；邮件走真实本地 SMTP 接收端。默认审批门在任何写操作前阻断，不产生事件、任务或邮件；显式注入 `AllowAllApprovalGate` 后真实创建日程、任务并投递邮件。**

---

## 1. 阶段目标与范围

### 1.1 来源

Phase 3.1 交付了声明式 Skill 核心（模型、注册表、校验、能力注册、引擎、审批门）。3.2 要求把核心变成**可运行的真实业务能力**：

> 注册内置 Skill；用真实数据源与真实外部服务验证端到端；高风险写操作必须被审批门阻断。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 内置 Skill | `weekly_report`、`business_analysis`、`meeting_management`、`task_followup` |
| 内部能力 | `sql.query`、`analysis.compute`、`chart.build`、`report.assemble`、`verification.check`、`text.render` |
| 远程能力 | `tasks.list`、`tasks.create`、`tasks.overdue`、`calendar.list`、`calendar.create`、`email.send` |
| 运行时装配 | `build_default_registry` / `build_default_capabilities` / `get_skill_engine` |
| 配置读取 | `EAE_SKILL_*`，未配置时回退到 `EAE_MCP_*`，再未配置返回失败 |
| 单测 | `tests/unit/test_skills_providers.py` 13 条 |
| 集成测试 | `tests/integration/test_skills_e2e.py` 8 条（真实 DuckDB / HTTP / SMTP） |

### 1.3 本阶段明确不做

- 不新增 API 路由（3.3）。
- 不新增前端页面（3.3）。
- 不实现持久化审批队列、审批人、超时、四眼原则（Phase 4）。
- 不修改 Skill 核心契约、LangGraph、既有 API/SSE。

---

## 2. 四个内置 Skill

`src/skills/builtin.py`。每个 Skill 都是声明式数据，仅通过能力名调用实现。

### 2.1 `weekly_report`（周报生成）

| 步骤 | 能力 | 风险 | 说明 |
| --- | --- | --- | --- |
| `weekly_sales` | `sql.query` | low | 按周聚合销售额（真实 DuckDB） |
| `growth` | `analysis.compute` | low | 首末周增长率 |
| `chart` | `chart.build` | low | ECharts 折线图数据 |
| `report` | `report.assemble` | low | Markdown 报告 |
| `subject` | `text.render` | low | 邮件标题 |
| `body` | `text.render` | low | 邮件正文（引用报告） |
| `notify` | `email.send` | **high** | 可选，`when=send_email`，需审批 |

输入：`question`（可选）、`send_email`（默认 false）、`recipient`。未请求邮件时 `notify` 被 `when` 跳过，结果为 `succeeded`；请求邮件时默认被审批门阻断为 `approval_required`。

### 2.2 `business_analysis`（经营分析）

| 步骤 | 能力 | 风险 | 说明 |
| --- | --- | --- | --- |
| `top_customers` | `sql.query` | low | 客户销售额聚合（真实 DuckDB） |
| `top_n` | `analysis.compute` | low | 取销售额 Top-N |
| `verify` | `verification.check` | low | 数据源行数与指标有限性校验 |
| `chart` | `chart.build` | low | ECharts 柱状图数据 |
| `report` | `report.assemble` | low | 含校验结论的 Markdown 报告 |

输入：`question`（可选）、`top_n`（1–10）。这是一个纯读型 Skill，不触发审批。

### 2.3 `meeting_management`（会议管理）

| 步骤 | 能力 | 风险 | 说明 |
| --- | --- | --- | --- |
| `existing` | `calendar.list` | low | 查询时间范围内日程 |
| `task_text` | `text.render` | low | 会议准备任务文本 |
| `create_event` | `calendar.create` | **high** | 创建日程 |
| `create_task` | `tasks.create` | **high** | 创建任务 |
| `invite_subject` / `invite_body` | `text.render` | low | 邀请邮件标题/正文 |
| `invite` | `email.send` | **high** | 发送邀请 |

输入：`title`、`start`、`end`、`attendees`（必填）、`description`。默认审批门在 `create_event` 处阻断；由于步骤按声明顺序执行，日历查询已经完成，但不会创建任何事件、任务或邮件。

### 2.4 `task_followup`（任务催办）

| 步骤 | 能力 | 风险 | 说明 |
| --- | --- | --- | --- |
| `tasks` | `tasks.list` | low | 真实 Task API 查询 |
| `overdue` | `tasks.overdue` | low | 识别逾期/停滞任务 |
| `subject` / `body` | `text.render` | low | 催办邮件标题/正文 |
| `reminder` | `email.send` | **high** | 发送催办邮件 |

输入：`recipient`（必填）、`status`、`limit`、`as_of`、`max_age_hours`。默认审批门在 `reminder` 处阻断。

---

## 3. 能力提供者

### 3.1 内部能力 `src/skills/providers/internal.py`

| 能力 | 实现 | 复用 |
| --- | --- | --- |
| `sql.query` | `SqlQueryProvider` | `SQLExecutor`（只读 guard、行数上限） |
| `analysis.compute` | `AnalysisProvider` | `AnalysisTool`（受控统计） |
| `chart.build` | `ChartProvider` | `ChartTool`（ECharts payload） |
| `report.assemble` | `ReportProvider` | `ReportTool`（Markdown 装配） |
| `verification.check` | `MetricsVerificationProvider` | 行数与数值有限性确定性校验 |
| `text.render` | `TextRenderProvider` | `str.format` 安全渲染 |

设计要点：

- 复用既有、已治理的工具，不复制业务逻辑；
- SQL 能力仍走只读 guard，写语句被拒绝；
- 所有 provider 返回 `CapabilityResult`，不把异常抛过能力边界；
- `report.assemble` 支持“section 列表 → Markdown”，也支持直接传入 `answer`。

### 3.2 远程能力 `src/skills/providers/remote.py`

| 能力 | 实现 | 配置 | 未配置行为 |
| --- | --- | --- | --- |
| `tasks.list` / `tasks.create` | `TasksProvider` | `EAE_SKILL_TASKS_API` | 返回 `ok=False`，不伪造任务 |
| `calendar.list` / `calendar.create` | `CalendarProvider` | `EAE_SKILL_CALENDAR_URL` | 返回 `ok=False`，不伪造事件 |
| `email.send` | `EmailProvider` | `EAE_SKILL_EMAIL_HOST` + `_FROM` | 返回 `ok=False`，`sent=False` |
| `tasks.overdue` | `TaskOverdueProvider` | 无外部依赖 | 纯计算 |

要点：

- 任务与日历通过真实 HTTP（`httpx`）调用，不做进程内 mock；
- 邮件通过真实 `smtplib` 投递；
- 未配置时明确失败，绝不声称“已发送 / 已创建”；
- `_HttpProvider` 统一超时、令牌头、错误归一化。

### 3.3 运行时装配 `src/skills/runtime.py`

- `build_default_registry()`：注册四个内置 Skill；
- `build_default_capabilities()`：注册全部能力，远程能力从 `EAE_SKILL_*` 读取，回退 `EAE_MCP_*`；
- `build_default_engine()`：默认注入 `BlockingApprovalGate`；
- `get_skill_engine()`：进程级缓存，配置变化时重建；
- `reset_skill_engine()`：测试/热重载用。

---

## 4. 引擎增强（相对 3.1）

为支持真实 Skill，3.2 在核心上做了三处**向后兼容**增强：

### 4.1 条件步骤 `when`

- `SkillStep.when` 可为 `$input` / `$step` 引用；
- 解析为假值时步骤记为 `skipped, ok=True`，不调用能力；
- 用于“仅在 `send_email=true` 时发送邮件”。

### 4.2 `$input` 默认值

```python
{"$input": "question", "default": "周报生成"}
```

- 输入缺失时使用 `default`；
- 无 `default` 仍按引用缺失报错。

### 4.3 可选步骤失败不误判整体失败

- 能力缺失且 `required=False` → `skipped`；
- 必需能力缺失 → 运行前 `SkillDependencyError`；
- 可选步骤失败 → 运行 `partial`，继续后续步骤。

这些增强都有单测覆盖，不改变 3.1 已有语义。

---

## 5. 真实端到端测试

`tests/integration/test_skills_e2e.py` 共 8 条，**没有任何工具调用被 mock**。

### 5.1 真实基础设施

| 组件 | 真实性 |
| --- | --- |
| DuckDB | 真实 `data/runtime/wwi.duckdb`（`Sales_Invoices` / `Sales_InvoiceLines` / `Sales_Customers`） |
| Task API | 真实本地 `ThreadingHTTPServer`，真实 HTTP 往返 |
| Calendar API | 同一真实本地 HTTP 服务 |
| SMTP | 自定义 `socketserver` 真实 SMTP 接收端，真实 SMTP 会话 |

### 5.2 读型 Skill 端到端

| 测试 | 断言 |
| --- | --- |
| `test_weekly_report_real_duckdb` | SQL 返回行数 > 0、增长率非空、报告含“周销售额/增长分析”、`notify` 被跳过 |
| `test_business_analysis_real_duckdb` | 客户行数 > 0、校验 `supported`、Top-N 有行、报告含“校验结论” |

### 5.3 默认审批门阻断（无副作用）

| 测试 | 断言 |
| --- | --- |
| `test_weekly_email_is_blocked_by_default` | 状态 `approval_required`、`notify` 阻断、**SMTP 无消息**、无任务创建 |
| `test_meeting_management_blocks_before_calendar_create` | 已发生 GET 查询、**无事件/任务/邮件** |
| `test_task_followup_blocks_before_email` | 逾期计数 = 2、`reminder` 阻断、**SMTP 无消息** |

### 5.4 显式审批后真实写操作

| 测试 | 断言 |
| --- | --- |
| `test_weekly_email_sends_after_approval` | 真实收到 1 封邮件，收件人与标题正确 |
| `test_meeting_management_writes_event_task_and_email` | 真实创建 1 个事件（标题正确）、1 个任务、1 封邀请邮件 |
| `test_task_followup_sends_after_approval` | 真实收到催办邮件，标题含“2 项”，正文含 `task-old` |

邮件断言使用 `email.parser.BytesParser` 解码 MIME，避免中文标题编码导致的误判。

---

## 6. 单元测试

`tests/unit/test_skills_providers.py` 13 条：

- 四个内置 Skill 均已注册、版本 `1.0.0`、`published`；
- 写操作步骤风险声明正确（`calendar.create` / `tasks.create` / `email.send`）；
- 周报邮件为条件步骤；
- `text.render` 正常渲染与缺占位符结构化失败；
- `tasks.overdue` 识别逾期与停滞任务；
- 校验成功/失败判定；
- 未配置日历/邮件不伪造成功；
- SQL guard 拒绝写语句；
- 报告 sections → Markdown；
- `when=false` 跳过邮件步骤。

---

## 7. 改动清单

### 7.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/skills/builtin.py` | 四个内置 Skill 定义与 SQL |
| `src/skills/runtime.py` | 默认注册表/能力/引擎装配与缓存 |
| `src/skills/providers/__init__.py` | 能力提供者导出 |
| `src/skills/providers/internal.py` | SQL/分析/图表/报告/校验/文本能力 |
| `src/skills/providers/remote.py` | Task/Calendar/SMTP/逾期能力 |
| `tests/unit/test_skills_providers.py` | 13 条单测 |
| `tests/integration/test_skills_e2e.py` | 8 条真实端到端 |
| `docs/upgrade/PHASE3_2_REPORT.md` | 本报告 |

### 7.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/skills/models.py` | 新增 `SkillStep.when` 与序列化 |
| `src/skills/engine.py` | `when` 条件、`$input` 默认值、可选步骤失败语义 |

### 7.3 未修改

- 既有 API、SSE、LangGraph、MCP、RBAC。
- 既有测试。
- Phase 3.1 的审批门契约。

---

## 8. 验证结果

### 8.1 单元测试

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**812 passed**。

其中 Skill 相关：

```powershell
python -m pytest tests/unit/test_skills_core.py tests/unit/test_skills_providers.py -q
```

结果：**45 passed**（32 + 13）。

### 8.2 真实端到端

```powershell
python -m pytest tests/integration/test_skills_e2e.py -q
```

结果：**8 passed**（真实 DuckDB + 本地 HTTP + 本地 SMTP，约 7.6s）。

### 8.3 静态检查

```powershell
python -m ruff check src tests alembic
```

结果：**All checks passed**。

---

## 9. 安全与边界

### 9.1 安全要点

- 默认审批门在任何写操作前阻断；测试显式断言“无事件 / 无任务 / 无邮件”。
- 远程能力未配置时明确失败，不伪造成功。
- SQL 能力仍只读；写语句被 guard 拒绝。
- 邮件只发送纯文本，凭据仅从环境变量读取。
- 审计沿用 3.1：步骤级 + 运行级，敏感字段脱敏。

### 9.2 已知边界

1. 真实 E2E 使用本地 HTTP / SMTP 替身服务（真实网络往返，但非生产第三方系统）；生产端点需配置 `EAE_SKILL_*`。
2. 内置 SQL 面向 WWI 数据集；其他数据集需替换 SQL 或扩展能力。
3. 同步能力未强制超时中断（沿用 3.1 边界）。
4. 审批队列仍为 Phase 4 范围；当前只阻断、不排队、不恢复。
5. `TasksProvider` 依赖既有 Task API 的响应结构；接口变化需同步适配。

---

## 10. 与既有系统的一致性

- 不改变任何既有 API URL、响应结构、SSE 语义；
- 不修改 LangGraph 节点与路由；
- Skill 默认禁用，升级后不新增执行面；
- 能力复用既有工具，避免两套业务逻辑；
- 远程能力复用 MCP 已建立的环境变量命名（`EAE_MCP_*` 回退）。

---

## 11. 复现方式

```powershell
# 1. 真实 DuckDB 已随仓库提供
Test-Path data/runtime/wwi.duckdb

# 2. 运行单测
$env:PYTHONPATH=(Get-Location).Path
$env:PYTHONIOENCODING='utf-8'
python -m pytest tests/unit/test_skills_core.py tests/unit/test_skills_providers.py -q

# 3. 运行真实端到端（本地 HTTP + SMTP 自动起停）
python -m pytest tests/integration/test_skills_e2e.py -q

# 4. 静态检查
python -m ruff check src tests alembic
```

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入 Phase 3.3 的条件。**

理由：

- 四个内置 Skill 全部可运行，读型与写型路径均覆盖；
- 真实 DuckDB / HTTP / SMTP 端到端 8 条通过；
- 默认审批门阻断所有写操作，显式审批后才真实写入；
- 单测 812 通过，ruff 通过；
- 对既有 API/SSE/LangGraph/MCP 零改动。

### 12.2 下一阶段

Phase 3.3：新增 `/api/skills/*`（列表、详情、运行、审计），完成错误映射（404/403/422/503），并实现 Vue Skill Center 页面与前端测试。

### 12.3 停止点

按用户指示，本阶段完成后不等待确认，直接进入 Phase 3.3。
