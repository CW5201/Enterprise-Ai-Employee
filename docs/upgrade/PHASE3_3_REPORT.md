# Phase 3.3 Skill Center API 与前端交付报告

- 交付日期：2026-12-10
- 交付范围：`/api/skills/*` 四个端点、错误映射、前端 Skill Center 页面与入口
- 明确不包含：Phase 4 持久化审批队列、审批人/四眼/超时、生产第三方系统联调
- 基线提交：`c534a78`（`feat: Phase 3.2 built-in skills and real end-to-end`）
- 工作分支：`main`
- 结论先行：**Skill Center 现在有完整的 HTTP 与 UI 面：可列出技能目录、查看声明式步骤与输入 Schema、按 JSON 输入运行技能、查看步骤级审计。默认禁用时接口安全降级（列表空、详情/运行 503）；高风险步骤运行返回 `status=approval_required`，前端显著提示“已被审批门阻断，未执行任何写操作”。**

---

## 1. 阶段目标与范围

### 1.1 来源

Phase 3.1/3.2 完成了 Skill 核心与四个内置 Skill 的真实端到端。3.3 要求：

> 新增 `/api/skills/*` 接口并接入前端，使技能可被浏览、运行与审计；错误必须映射为明确状态码。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| API | `GET /api/skills`、`GET /api/skills/audit`、`GET /api/skills/{name}`、`POST /api/skills/{name}/run` |
| 错误映射 | 404 / 403 / 422 / 503 |
| 权限 | 读 `tasks:read`、审计 `audit:read`；技能级权限由引擎强制 |
| 前端 API | `src/api/skills.ts` + 类型 + `parseSkillInputs` |
| 前端页面 | `views/skills/SkillsView.vue`、路由 `/skills`、侧边栏入口 |
| 后端测试 | `tests/unit/test_skills_api.py` 11 条 |
| 前端测试 | `src/api/skills.test.ts` 4 条 |

### 1.3 本阶段明确不做

- 不实现持久化审批队列（Phase 4）。
- 不新增技能编辑/发布界面（技能仍由代码注册）。
- 不改变既有 API、SSE、LangGraph、MCP。

---

## 2. 设计选择

### 2.1 复用既有认证与权限码

沿用 Phase 1.6 的 `CurrentUser` / `require_permission`，不新增 RBAC 种子权限：

- 列表与详情：`tasks:read`；
- 运行：路由层 `tasks:read`，技能自身声明的 `permissions` 由引擎在运行前强制（例如 `meeting_management` 需要 `tasks:write`）；
- 审计：`audit:read`。

这样只读用户能运行纯读技能（如 `weekly_report`），而写型技能仍被引擎拒绝，避免用一个粗粒度路由权限误伤或误放行。

### 2.2 禁用即安全降级

`skills.enabled=false`（默认）时：

- 列表返回空数组（200），前端显示“未启用”；
- 详情与运行返回 `503`，与 MCP “禁用时调用返回 503”一致。

### 2.3 审批不经 API 放行

运行请求只有 `inputs` 与可选 `version`，没有 `approved` 字段。高风险步骤始终由运行时 `BlockingApprovalGate` 处理，返回 `status=approval_required`，不会因为调用方“传了参数”就执行写操作。Phase 4 接入审批队列后再提供审批动作。

---

## 3. API 端点

`src/api/routes/skills.py`

### 3.1 `GET /api/skills`

- Query：`include_unpublished=false`
- 返回：每个技能最新可运行版本的完整定义（含 `input_schema`、`steps`、`effective_risk`、`requires_approval`、`permissions`、`tags`）
- 权限：`tasks:read`

### 3.2 `GET /api/skills/audit`

- Query：`limit`（1–1000，默认 100）
- 返回：最近的步骤级与运行级审计，倒序，参数已脱敏
- 权限：`audit:read`

### 3.3 `GET /api/skills/{name}`

- Query：`version`、`include_unpublished`
- 返回：单个技能定义
- 权限：`tasks:read`
- 注意：`/skills/audit` 声明在 `/skills/{name}` 之前，避免 `audit` 被当作技能名。

### 3.4 `POST /api/skills/{name}/run`

请求：

```json
{
  "inputs": {"top_n": 5},
  "version": "1.0.0"
}
```

返回 `SkillRunOut`：

```json
{
  "run_id": "skill-...",
  "skill": "business_analysis",
  "version": "1.0.0",
  "qualified_name": "business_analysis@1.0.0",
  "status": "succeeded",
  "ok": true,
  "steps": [{"step_id": "top_customers", "capability": "sql.query", "status": "succeeded", "ok": true, "risk_level": "low", "data": {}, "duration_ms": 12.3, "approval": null}],
  "output": {"report": {"report_markdown": "..."}},
  "error": null,
  "duration_ms": 20.1,
  "approval_required": false
}
```

高风险步骤未获审批时：

```json
{
  "status": "approval_required",
  "ok": false,
  "approval_required": true,
  "error": "step 'create_event' requires approval; run stopped before executing it",
  "steps": [{ "step_id": "create_event", "status": "approval_required", "approval": {"approved": false, "reason": "approval workflow is not implemented yet..."} }]
}
```

- 权限：`tasks:read` + 技能级权限

---

## 4. 错误映射

| 异常 | HTTP | 说明 |
| --- | --- | --- |
| `SkillDisabledError` | 503 | Skill Center 未启用 |
| `SkillNotFoundError` | 404 | 技能/版本不存在或未发布 |
| `SkillPermissionError` | 403 | 缺少技能级权限 |
| `SkillValidationError` | 422 | 输入不符合 JSON Schema，`detail.errors` 为结构化列表 |
| `SkillDependencyError` | 503 | 必需能力未注册（部署配置问题） |

422 返回示例：

```json
{
  "detail": {
    "message": "invalid skill input at <root>: 'recipient' is a required property",
    "errors": [
      {"path": "", "message": "'recipient' is a required property", "validator": "required"}
    ]
  }
}
```

审批阻断不是异常，而是 200 + `status=approval_required`，便于前端展示完整步骤上下文。

---

## 5. 权限与审批

- 路由依赖：`require_permission("tasks:read")` / `("audit:read")`；
- 引擎内：`_authorize(skill, user)` 强制技能 `permissions`，superuser 放行，匿名沿既有 `EAE_AUTH_MODE` 行为；
- 审批：始终先询问 `ApprovalGate`，默认 `BlockingApprovalGate` 拒绝，引擎记录 `approval_required` 并停止；
- 不存在通过 API 参数绕过审批的路径。

---

## 6. 响应模型

Pydantic 模型保证契约稳定：

- `SkillOut` / `SkillStepOut`：目录与详情；
- `SkillRunRequest` / `SkillRunOut` / `SkillStepResultOut`：运行；
- `SkillAuditOut`：审计。

所有字段与引擎内部模型 `to_dict()` 对齐，前端 TypeScript 类型一一对应。

---

## 7. 前端 Skill Center

`src/frontend/Vue3/src/views/skills/SkillsView.vue`

### 7.1 页面结构

- 页头：标题、说明、刷新；
- 加载失败 `el-alert`；未启用时提示 `SKILLS_ENABLED=false`；
- Tabs：
  - **技能目录**：表格展示技能（名称、说明、综合风险、是否需审批、所需权限）；展开行显示输入 Schema 与步骤表（步骤/能力/说明/风险/审批/失败策略）；
  - **运行审计**：时间、技能、步骤（或“运行汇总”）、状态、审批、耗时、调用者、错误。

### 7.2 运行对话框

- 展示综合风险、审批标记、所需权限、输入 Schema；
- 输入 JSON 对象（复用对象校验规则，空输入视为 `{}`）；
- 运行后展示：
  - 状态标签（`succeeded` / `partial` / `approval_required` / `failed`）；
  - `approval_required` 时显示警告：**已被审批门阻断，未执行任何写操作**，并说明 Phase 4 才接入审批队列；
  - 步骤表：每步状态、风险、耗时、错误；
  - 运行输出 JSON 与总错误。
- 运行成功后自动刷新审计。

### 7.3 入口

- 路由：`/skills`，标题“Skill 中心”；
- 侧边栏：在“MCP 工具”之后新增“Skill 中心”，图标 `MagicStick`。

---

## 8. 前端 API 与类型

`src/frontend/Vue3/src/api/skills.ts`：

```ts
listSkills(includeUnpublished?)
getSkill(name, version?)
runSkill(name, body)
listSkillAudit(limit)
parseSkillInputs(text)
```

`src/frontend/Vue3/src/types/index.ts` 新增：

- `SkillRiskLevel`、`SkillRunStatus`、`SkillStepStatus`；
- `SkillStepDefinition`、`SkillDefinition`；
- `SkillRunBody`、`SkillApproval`、`SkillStepResult`、`SkillRunResult`；
- `SkillAuditRecord`。

`parseSkillInputs` 与 MCP `parseArguments` 语义一致：空→`{}`，非法 JSON→明确错误，数组/原始值→拒绝。

---

## 9. 改动清单

### 9.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/api/routes/skills.py` | Skills API 路由与错误映射 |
| `tests/unit/test_skills_api.py` | 11 条 API 单测 |
| `src/frontend/Vue3/src/api/skills.ts` | 前端 API 与输入解析 |
| `src/frontend/Vue3/src/api/skills.test.ts` | 4 条前端单测 |
| `src/frontend/Vue3/src/views/skills/SkillsView.vue` | Skill Center 页面 |
| `docs/upgrade/PHASE3_3_REPORT.md` | 本报告 |

### 9.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/skills/engine.py` | 新增 `get_skill()` 访问器 |
| `src/api/main.py` | 挂载 `skills_router`（`/api`，需认证） |
| `src/frontend/Vue3/src/router/index.ts` | 新增 `/skills` 路由 |
| `src/frontend/Vue3/src/components/Sidebar.vue` | 新增“Skill 中心”入口 |
| `src/frontend/Vue3/src/types/index.ts` | 新增 Skill 类型 |

### 9.3 未修改

- 既有 API 路径/响应、SSE、LangGraph、MCP、数据库迁移。
- 既有测试。

---

## 10. 验证结果

### 10.1 后端单测

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**823 passed**（3.1 的 812 + 3.3 新增 11）。

Skills API 专项：

```powershell
python -m pytest tests/unit/test_skills_api.py -q
```

结果：**11 passed**。

覆盖：

- 列表返回四个内置技能与 Schema；
- 详情与未知技能 404；
- 禁用时列表空、详情/运行 503；
- 读型技能成功运行；
- 高风险步骤返回 `approval_required`（`approved=false`、无副作用）；
- 输入校验 422（结构化 errors）；
- 技能级权限 403；
- 审计记录运行汇总；
- App 装配：禁用/启用两种模式经 TestClient 验证。

### 10.2 真实端到端（回归）

```powershell
python -m pytest tests/integration/test_skills_e2e.py -q
```

结果：**8 passed**（真实 DuckDB + 本地 HTTP + 本地 SMTP）。

### 10.3 静态检查

```powershell
python -m ruff check src tests alembic
```

结果：**All checks passed**。

### 10.4 前端

```powershell
$env:PATH="F:\Learningsoftware\node\versions\24.11.1;$env:PATH"
npm run test        # 27 passed（6 个测试文件）
npm run type-check  # 通过
npm run build       # 通过
```

---

## 11. 安全与边界

### 11.1 安全要点

- 默认禁用，升级不新增执行面；
- 高风险步骤只能产生 `approval_required`，API 无放行参数；
- 输入先按 JSON Schema 校验，非法输入 422 且不触达能力；
- 技能级权限在引擎内强制，不依赖前端；
- 审计参数脱敏，不记录密码/令牌；
- 无 traceback 泄漏，异常统一映射为稳定状态码。

### 11.2 已知边界

1. 审计仍是进程内列表，重启丢失；Phase 4 持久化。
2. 审批只阻断不排队；Phase 4 提供批准/恢复。
3. 技能目录只读；新增/发布技能仍需代码或后续管理面。
4. 前端未做技能输入的逐字段表单（当前为 JSON 对象 + Schema 展示），保持与 MCP 工具中心一致。
5. 兼容 MCP 前端 `ApiClient` 只支持 get/post 的约束（本阶段无需其他方法）。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入 Phase 3.4 的条件。**

理由：

- 四个端点、错误映射、权限、审计全部落地；
- 后端 11 条 API 单测、全量 823 条单测、8 条真实 E2E 通过；
- 前端 27 条单测、type-check、build 通过；
- 高风险步骤在 API 与 UI 均清晰呈现为 `approval_required`，无放行旁路；
- 对既有 API/SSE/LangGraph/MCP 零改动。

### 12.2 下一阶段

Phase 3.4：收口审批门展示与步骤审计、补验收测试、跑全量回归（含真实 PostgreSQL）、更新 README 并编写 3.4 报告。

### 12.3 停止点

按用户指示，本阶段完成后不等待确认，直接进入 Phase 3.4。
