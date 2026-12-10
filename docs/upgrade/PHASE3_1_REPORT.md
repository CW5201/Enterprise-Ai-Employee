# Phase 3.1 Enterprise Skill Center 核心交付报告

- 交付日期：2026-12-10
- 交付范围：Skill 数据模型、版本/状态注册表、JSON Schema 输入校验、能力注册、执行引擎、审计、审批门
- 明确不包含：四个内置 Skill 的业务实现、`/api/skills/*`、前端 Skill Center、Phase 4 持久化审批队列
- 基线提交：`5f2cbdd`（`feat: Phase 2.4 MCP tool center frontend and audit page`）
- 工作分支：`main`
- 结论先行：**Skill Center 的核心契约已经落地：技能是带版本、状态、权限、输入 Schema 和声明式步骤的数据；执行引擎负责校验、授权、能力解析、审批门与审计。默认审批门会阻断所有高风险步骤，不会因为调用者发起了技能就直接执行写操作。**

---

## 1. 阶段目标与范围

### 1.1 来源

`docs/upgrade/AUDIT_AND_PLAN.md` Phase 3 要求：

> Skill Schema / 版本 / 发布 / 校验 / 执行引擎。
> 输入 Schema 校验失败要有明确错误；工具依赖缺失时失败策略要生效；
> 高风险步骤必须产生审批而不是直接执行。

Phase 3 拆分为：

- 3.1 核心（本报告）
- 3.2 四个内置 Skill + 真实端到端
- 3.3 API + 前端 Skill Center
- 3.4 审批门收口 + 验收报告

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 数据模型 | `SkillDefinition` / `SkillStep` / `SkillRunResult` / `SkillStepResult` / `CapabilityResult` |
| 版本与状态 | `draft` / `published` / `deprecated` / `disabled`，同名多版本 |
| 注册表 | `SkillRegistry`：注册、替换、版本选择、发布、废弃、禁用 |
| 输入校验 | JSON Schema（`jsonschema` Draft 2020-12），结构化错误 |
| 能力注册 | `CapabilityRegistry` + 可调用/工具适配器 |
| 执行引擎 | 引用解析、依赖预检、权限、审批门、步骤执行、失败策略 |
| 审计 | 步骤级 + 运行级内存审计，敏感字段脱敏 |
| 审批门 | `BlockingApprovalGate`（默认拒绝）、`AllowAllApprovalGate` / `StaticApprovalGate`（测试/显式信任） |
| 配置 | `skills.*` 配置段与 `SkillSettings` |
| 依赖 | 声明 `jsonschema==4.26.0` 及锁定传递依赖 |
| 测试 | `tests/unit/test_skills_core.py` 32 条 |

### 1.3 本阶段明确不做

- 不实现具体业务 Skill（周报、经营分析、会议、催办在 3.2）。
- 不新增 API 路由与前端页面（3.3）。
- 不实现持久化审批队列、审批人、过期、四眼原则（Phase 4）。
- 不修改 LangGraph 核心、既有 API、SSE 语义。
- 不做数据库迁移；本阶段没有持久化新表。

---

## 2. 设计选择

### 2.1 为什么 Skill 是声明式数据

Skill 不是任意 Python 脚本，而是“名称 + 版本 + 输入 Schema + 步骤列表”。好处：

- 契约可枚举、可展示、可校验，前端 Skill Center 可以直接读取；
- 每个步骤只引用一个已注册能力，权限和风险按步骤声明；
- 执行路径固定，避免模型生成任意代码；
- Phase 4 的审批队列只需按步骤拦截，不需要理解每段业务代码。

### 2.2 为什么能力与实现解耦

Skill 只依赖能力名（如 `sql.query`、`email.send`），不 import 具体工具。运行时由 `CapabilityRegistry` 注入：

- 单元测试注入假能力，验证引擎语义；
- 生产注入真实 DuckDB / Task API / Calendar API / SMTP；
- 后续替换某个实现（例如把 MCP 工具作为能力）不影响 Skill 定义。

### 2.3 为什么默认禁用

`skills.enabled` 默认 `false`，与 MCP 一致。已有部署升级后：

- 不会多出可执行入口；
- 不会因为配置缺省而触发邮件、任务或日历写操作；
- 运维显式设置 `SKILLS_ENABLED=true` 后才启用 Skill Center。

### 2.4 为什么审批门默认拒绝

Phase 3 验收要求“高风险步骤产生审批而非直接执行”，但审批队列属于 Phase 4。当前策略：

- 步骤声明 `risk_level=high` 或 `requires_approval=true` 时，先询问 `ApprovalGate`；
- 默认 `BlockingApprovalGate` 返回 `approved=false`；
- 引擎记录 `approval_required`，停止运行，不调用能力；
- Phase 4 注入真实队列即可放开，不需要改 Skill 或引擎。

### 2.5 为什么失败策略放在步骤上

不同步骤的失败语义不同：

- SQL 指标失败：整个技能失败；
- 图表/邮件等增强步骤失败：可跳过，报告仍可产出；
- 可选能力缺失：`on_missing=skip` 记录跳过；必需能力缺失：运行前直接失败。

因此 `required`、`on_missing`、`on_error` 都在步骤级声明，并在执行前预检。

---

## 3. 数据模型

`src/skills/models.py`

### 3.1 `SkillStep`

| 字段 | 含义 |
| --- | --- |
| `id` | 步骤唯一标识（同一技能内不可重复） |
| `capability` | 能力名，如 `sql.query` |
| `input` | 静态参数；支持 `$step` / `$input` 引用 |
| `risk_level` | `low` / `medium` / `high` |
| `requires_approval` | 显式要求审批（即使风险不是 high） |
| `required` | 是否必需 |
| `when` | 可选条件，解析为假时跳过 |
| `on_missing` | 能力缺失：`fail` / `skip` |
| `on_error` | 执行失败：`fail` / `skip` |

`__post_init__` 校验空 id、空能力、非法风险、非法策略。

### 3.2 `SkillDefinition`

| 字段 | 含义 |
| --- | --- |
| `name` / `version` | 技能标识与版本 |
| `description` / `tags` | 展示与检索 |
| `input_schema` / `output_schema` | JSON Schema |
| `steps` | 声明式步骤 |
| `permissions` | 运行技能所需权限码 |
| `risk_level` | 技能级风险 |
| `status` | `draft` / `published` / `deprecated` / `disabled` |
| `metadata` | 扩展信息 |
| 时间戳 | `created_at` / `published_at` / `deprecated_at` |

派生属性：

- `effective_risk`：技能级与所有步骤的最高风险；
- `requires_approval`：任一高风险/显式审批步骤；
- `required_capabilities`：按声明顺序去重的能力名。

### 3.3 运行结果

`SkillRunResult` 包含：

- `run_id`、`skill`、`version`、`status`、`ok`；
- 每个步骤的 `status` / `ok` / `risk_level` / `data` / `error` / `duration_ms` / `approval`；
- `output`：成功步骤 `id -> data`；
- `approval_required` 便捷属性。

运行状态：

- `succeeded`：所有必需步骤成功；
- `failed`：必需步骤失败或引用无法解析；
- `approval_required`：高风险步骤被审批门阻断；
- `partial`：仅可选步骤失败/跳过。

---

## 4. 注册表与版本

`src/skills/registry.py`

- 以 `name -> version -> definition` 存储；
- `register()` 校验输入/输出 Schema，重复 `name@version` 需显式 `replace=True`；
- `get(name, version=None)` 默认返回最新 `published` 版本；
- `include_unpublished=True` 可看到 draft/deprecated，但 `disabled` 永远拒绝；
- `publish()` / `deprecate()` / `disable()` 管理生命周期；
- 版本排序不引入 `packaging` 依赖，使用数字/非数字分段比较，`1.10.0` 正确大于 `1.9.0`；
- `list()` 每个技能只返回最新可运行版本。

---

## 5. 输入校验

`src/skills/validation.py`

- 使用 `jsonschema` 的 `Draft202012Validator`；
- `check_schema()` 在注册时拒绝非法 Schema；
- `validate_inputs()` 返回干净输入或抛出 `SkillValidationError`；
- 错误统一为：

```json
{
  "path": "top_n",
  "message": "42 is greater than the maximum of 10",
  "validator": "maximum"
}
```

- 空 Schema 仍要求对象，避免把数组/原始值当参数；
- `additionalProperties: false` 会拒绝拼写错误的字段。

---

## 6. 能力注册

`src/skills/capabilities.py`

- `CapabilityProvider` 协议：`call(arguments, *, user=None) -> CapabilityResult`；
- `CapabilityRegistry`：注册、替换、查询、注销、名称列表；
- `CallableCapabilityProvider`：把普通函数适配为能力；
- `ToolCapabilityProvider`：把现有 `ToolRegistry` 的 `ToolResult` 适配为能力；
- 未注册能力在运行前预检，不会执行部分步骤后才失败。

---

## 7. 执行引擎

`src/skills/engine.py`

执行顺序：

1. 检查 `skills.enabled`；
2. 解析版本（默认最新 published）；
3. 检查步骤数不超过 `max_steps`；
4. JSON Schema 校验输入；
5. 校验技能级权限（匿名调用保持既有开放模式；superuser 放行）；
6. 能力依赖预检；
7. 按声明顺序执行步骤：
   - 解析 `when`，为假则跳过；
   - 解析 `$input` / `$step` 引用；
   - 高风险步骤先过审批门；
   - 调用能力；
   - 失败按 `required` / `on_error` 决定中止或继续；
8. 汇总输出、状态与耗时；
9. 写步骤级与运行级审计。

引用语法：

```python
{"$input": "question", "default": "周报生成"}
{"$step": "weekly_sales", "path": "rows"}
```

引用缺失会产生明确的步骤错误，例如：

> reference to step 'first' has no successful output

---

## 8. 审批门与审计

### 8.1 审批门

`src/skills/approval.py`

- `ApprovalRequest`：运行 ID、技能、步骤、输入、调用者；
- `ApprovalDecision`：是否通过、审批 ID、原因；
- `BlockingApprovalGate`：默认拒绝，原因明确说明 Phase 4 尚未实现；
- `AllowAllApprovalGate`：仅测试/显式信任；
- `StaticApprovalGate`：固定结果，便于集成；
- 审批门自身异常时 **fail closed**，按拒绝处理。

### 8.2 审计

- 每个步骤记录：时间、运行 ID、技能、版本、步骤、能力、状态、风险、耗时、错误、调用者、脱敏参数；
- 运行结束记录一条 summary；
- `password` / `secret` / `token` / `api_key` / `authorization` 等字段替换为 `***`；
- 审计数量按 `skills.audit_limit` 截断；
- 审计 sink 异常不会中断执行。

---

## 9. 改动清单

### 9.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/skills/__init__.py` | 核心公共导出 |
| `src/skills/errors.py` | Skill 错误体系 |
| `src/skills/models.py` | 数据模型与风险工具 |
| `src/skills/validation.py` | JSON Schema 校验 |
| `src/skills/registry.py` | 版本/状态注册表 |
| `src/skills/capabilities.py` | 能力协议与注册表 |
| `src/skills/approval.py` | 审批门 |
| `src/skills/engine.py` | 执行引擎 |
| `tests/unit/test_skills_core.py` | 32 条核心单测 |
| `docs/upgrade/PHASE3_1_REPORT.md` | 本报告 |

### 9.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/core/config_loader.py` | 新增 `SkillSettings` 与 `Settings.skills` |
| `config/settings.yaml` | 新增 `skills` 配置段（默认 disabled） |
| `requirements.txt` / `pyproject.toml` | 声明 `jsonschema==4.26.0` |
| `requirements.lock` | 锁定 jsonschema 及其传递依赖 |

### 9.3 未修改

- 既有 API、SSE、LangGraph、MCP、RBAC、数据库迁移。
- 既有测试。

---

## 10. 验证结果

### 10.1 核心单测

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit/test_skills_core.py -q
```

结果：**32 passed**。

覆盖：

- 配置解析与默认禁用；
- 风险派生、重复步骤、非法风险；
- required/type/enum/additionalProperties 校验；
- 注册、版本排序、draft/deprecated/disabled；
- Schema 非法拒绝；
- 成功执行与引用解析；
- 输入错误不执行；
- 必需能力缺失 vs 可选能力跳过；
- 高风险默认阻断、审批通过执行、审批异常 fail closed；
- 权限与 superuser、匿名兼容；
- 可选失败 partial、必需失败停止；
- 引用失败、审计脱敏、禁用引擎、max_steps。

### 10.2 全量单测

当前工作区全量 `tests/unit`：**812 passed**（含 3.2 新增 13 条）。

### 10.3 静态检查

```powershell
python -m ruff check src tests alembic
```

结果：**All checks passed**。

### 10.4 数据库

本阶段不涉及持久化结构，无需 PostgreSQL 迁移验证。真实 DuckDB / HTTP / SMTP 端到端在 3.2 验证。

---

## 11. 安全与边界

### 11.1 安全要点

- 默认禁用，升级不增加执行面。
- 高风险步骤默认阻断，不存在“调用即执行”。
- 审批门异常 fail closed。
- 输入先校验再执行，非法输入不触达能力。
- 能力白名单由注册表控制，Skill 不能直接 import 工具。
- 审计参数脱敏；不记录密码/令牌。
- SQL 能力复用只读 guard，仍拒绝写语句。

### 11.2 已知边界

1. 审计是进程内列表，重启丢失；Phase 4 接持久化。
2. `default_timeout_seconds` 已配置但未强制中断同步能力；同步超时需要线程/进程隔离，后续再做。
3. 技能定义目前由代码注册；YAML 热加载未实现。
4. 版本选择按语义化分段排序，不完整支持 SemVer 预发布优先级。
5. `partial` 状态表示可选步骤失败；API/前端需要在 3.3 明确展示。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入 Phase 3.2 的条件。**

理由：

- 核心契约、版本/状态、校验、能力注册、执行、审计、审批门全部落地；
- 32 条核心单测与全量 812 条单测通过，ruff 通过；
- 默认行为安全：未启用不执行，高风险默认阻断；
- 对既有 API/SSE/LangGraph/MCP 零改动。

### 12.2 下一阶段

Phase 3.2 将注册四个内置 Skill，并用真实 DuckDB、真实本地 HTTP Task/Calendar 服务、真实本地 SMTP 捕获完成端到端验证。

### 12.3 停止点

按用户指示，本阶段完成后不等待确认，直接进入 Phase 3.2。
