# Phase 3.4 审批门收口与 Skill Center 验收报告

- 交付日期：2026-12-10
- 交付范围：审批结论前端收口、API 验收测试、全量回归、README 更新
- 明确不包含：Phase 4 持久化审批队列（审批人 / 四眼 / 超时 / 恢复）
- 基线提交：`1270e81`（`feat: Phase 3.3 skill center API and frontend`）
- 工作分支：`main`
- 结论先行：**Phase 3（Enterprise Skill Center）完成收口。高风险步骤在 API、审计与 UI 三处都以 `approval_required` 清晰呈现，且没有任何放行旁路；系统在真实 PostgreSQL、真实 DuckDB、真实 MCP/HTTP、真实 SMTP 与前端构建下全部回归通过。**

---

## 1. 阶段目标与范围

### 1.1 来源

Phase 3.1–3.3 依次完成了 Skill 核心、四个内置 Skill + 真实端到端、API + 前端。3.4 要求：

> 收口审批门与步骤审计展示，补验收测试，跑全量回归，更新文档并给出是否完成 Phase 3 的结论。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 前端收口 | 运行步骤表新增“审批”列（已通过 / 待审批 + 原因提示） |
| 验收测试 | `tests/integration/test_skills_acceptance.py` 6 条（真实 DuckDB + 真实 API） |
| 全量回归 | 单元、真实 PG、MCP、API/SSE、Skill E2E、前端 test/type-check/build |
| 文档 | README 新增 Phase 3.1–3.4 说明 |
| 报告 | 本报告 |

### 1.3 本阶段明确不做

- 不实现持久化审批队列（Phase 4）。
- 不做审批人分配、四眼原则、超时自动拒绝、断点恢复。
- 不改变既有 API/SSE/LangGraph/MCP 行为。

---

## 2. 验收标准

本阶段验收以可执行断言为准：

1. 默认禁用：`SKILLS_ENABLED=false` 时列表为空、详情/运行 503。
2. 输入校验：违反 JSON Schema 返回 422 与结构化错误。
3. 权限：技能级权限缺失返回 403；superuser 放行。
4. 依赖：必需能力未注册返回 503。
5. 高风险：默认审批门返回 `approval_required`，写能力调用次数为 0。
6. 审计：步骤级与运行级记录可查，参数脱敏。
7. 真实数据：读技能在真实 DuckDB 上返回非空结果。
8. 前端：`approval_required` 显著提示，步骤表展示状态/风险/审批/耗时/错误。

---

## 3. 前端审批收口

`src/frontend/Vue3/src/views/skills/SkillsView.vue`

### 3.1 运行结果

- 状态标签：`succeeded`（成功）、`partial`（部分）、`approval_required`（待审批）、`failed`（失败）。
- `approval_required=true` 时显示警告：

> 该运行包含高风险步骤，已被审批门阻断，未执行任何写操作
> 审批队列将在 Phase 4 接入；当前只记录 approval_required，不会自动放行。

### 3.2 步骤表

每步展示：步骤、能力、状态、风险、**审批**、耗时、错误。

- 审批列：`已通过`（绿）/ `待审批`（橙）/ `—`；
- 鼠标悬停显示审批原因（`approval.reason`）；
- 错误列展示 `approval_required` 的具体原因与失败信息。

### 3.3 审计页

审计表展示时间、技能、步骤（或“运行汇总”）、状态、审批、耗时、调用者、错误，便于从一次运行追溯到每一步与阻断点。

---

## 4. API 验收测试

`tests/integration/test_skills_acceptance.py`，6 条，全部通过真实 HTTP API（FastAPI `TestClient`）与真实 DuckDB：

| 测试 | 断言 |
| --- | --- |
| `test_catalog_is_declarative` | 4 个内置技能；每个含对象 Schema 与步骤；步骤只有能力名，无 `code` / `script` |
| `test_read_skill_runs_on_real_duckdb` | `business_analysis` 返回 `succeeded`，SQL 行数 > 0，校验 `supported` |
| `test_high_risk_run_is_blocked_without_side_effect` | `weekly_report(send_email=true)` 返回 `approval_required`，`notify.approval.approved=false`，**邮件能力零调用** |
| `test_audit_exposes_blocked_step` | 审计同时含被阻断步骤与 `approval_required` 运行汇总 |
| `test_invalid_input_returns_structured_422` | 缺 `recipient` 返回 422，`errors[0].validator=required` |
| `test_unknown_skill_returns_404` | 未知技能 404 |

说明：

- 读步骤用真实 `data/runtime/wwi.duckdb` 与既有内部工具；
- 邮件能力用记录型 provider，断言“被阻断时从不被调用”，而不是只看返回值；
- 与 3.2 的 8 条引擎级 E2E 互补：3.2 验证引擎与真实外部服务，3.4 验证 API 面与前端契约。

---

## 5. 全量回归

### 5.1 静态检查

```powershell
python -m ruff check src tests alembic
```

结果：**All checks passed**。

### 5.2 单元测试

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**823 passed**。

### 5.3 真实 PostgreSQL

容器 `eae-postgres` healthy 后：

```powershell
$env:POSTGRES_INTEGRATION='1'
$env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'
$env:POSTGRES_USER='eae'
$env:POSTGRES_PASSWORD='eae_local_test'
python -m pytest tests/integration/test_postgres_infra.py `
  tests/integration/test_auth_rbac.py `
  tests/integration/test_department_isolation.py `
  tests/integration/test_report_objects.py `
  tests/integration/test_task_report_persistence.py -q
```

结果：**50 passed, 1 skipped**（跳过项为 live MinIO，`MINIO_INTEGRATION=1` 才运行）。

### 5.4 MCP 集成

```powershell
$env:MCP_INTEGRATION='1'
python -m pytest tests/integration/test_mcp_stdio.py `
  tests/integration/test_mcp_builtin_servers.py `
  tests/integration/test_mcp_adapters.py `
  tests/integration/test_mcp_http.py -q
```

结果：**10 passed**（真实 stdio / HTTP 传输）。

### 5.5 API / SSE

```powershell
python -m pytest tests/unit/test_phase6_api_routes.py `
  tests/unit/test_phase6_sse.py `
  tests/unit/test_phase6_stream_evidence.py -q
```

结果：**43 passed**。

### 5.6 Skill 端到端与验收

```powershell
python -m pytest tests/integration/test_skills_e2e.py `
  tests/integration/test_skills_acceptance.py -q
```

结果：**14 passed**（8 条真实外部服务 E2E + 6 条 API 验收）。

### 5.7 前端

```powershell
$env:PATH="F:\Learningsoftware\node\versions\24.11.1;$env:PATH"
npm run test        # 27 passed（6 个测试文件）
npm run type-check  # 通过
npm run build       # 通过（vite 构建成功）
```

---

## 6. 缺陷与修复

本阶段发现并修复的问题：

| 问题 | 修复 |
| --- | --- |
| 验收测试 `business_analysis` 返回 503 | 未注册 `verification.check`；补注册 `MetricsVerificationProvider` |
| ruff 报导入顺序 | 调整验收测试的本地导入顺序 |
| 直调路由时 `version` 是 `Query` 对象 | 测试显式传 `version=None` / `include_unpublished=False`（与 MCP 测试约定一致） |

---

## 7. 改动清单

### 7.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `tests/integration/test_skills_acceptance.py` | 6 条 API 验收测试（真实 DuckDB） |
| `docs/upgrade/PHASE3_4_REPORT.md` | 本报告 |

### 7.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/frontend/Vue3/src/views/skills/SkillsView.vue` | 运行步骤表新增审批列与原因提示 |
| `README.md` | 新增 Phase 3.1–3.4 说明 |

### 7.3 未修改

- 既有 API、SSE、LangGraph、MCP、RBAC、数据库迁移。
- 既有测试。

---

## 8. 安全与边界

### 8.1 安全要点

- 默认禁用；升级不新增执行面。
- 高风险步骤只能 `approval_required`；API 无放行参数；审批门异常 fail closed。
- 输入先校验后执行；非法输入 422 且不触达能力。
- 能力白名单由注册表控制；Skill 定义无可执行代码。
- SQL 只读；远程未配置明确失败；审计脱敏。

### 8.2 已知边界（Phase 4 处理）

1. 审批只阻断、不排队、不分配审批人、不恢复运行。
2. 审计为进程内列表，重启丢失。
3. 同步能力未强制超时中断。
4. 技能仅由代码注册，无 YAML 热加载 / 管理面。
5. live MinIO 未验证（Docker Hub 拉取失败）；不影响 Skill Center。

---

## 9. Phase 3 总体回顾

| 阶段 | 交付 | 提交 |
| --- | --- | --- |
| 3.1 | Skill 模型/版本/校验/能力/引擎/审批门 | `1e8ab0d` |
| 3.2 | 四个内置 Skill + 真实 E2E | `c534a78` |
| 3.3 | API + 前端 Skill Center | `1270e81` |
| 3.4 | 审批收口 + 验收 + 报告 | 本次提交 |

Phase 3 形成了一个完整、可观测、默认安全的技能执行体系：

- **声明式**：技能是数据，不是代码；
- **可解耦**：能力注入，内部工具与远程服务统一抽象；
- **默认安全**：未启用不执行，高风险只产生审批；
- **可审计**：每次运行与每一步可追溯；
- **可扩展**：Phase 4 只需替换 `ApprovalGate` 为持久化队列。

---

## 10. 复现方式

```powershell
# 后端
$env:PYTHONPATH=(Get-Location).Path
$env:PYTHONIOENCODING='utf-8'
python -m ruff check src tests alembic
python -m pytest tests/unit -q
python -m pytest tests/integration/test_skills_e2e.py tests/integration/test_skills_acceptance.py -q

# 真实 PostgreSQL（先启动 docker postgres 并等待 healthy）
$env:POSTGRES_INTEGRATION='1'; $env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'; $env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'; $env:POSTGRES_USER='eae'; $env:POSTGRES_PASSWORD='eae_local_test'
python -m pytest tests/integration/test_postgres_infra.py tests/integration/test_auth_rbac.py `
  tests/integration/test_department_isolation.py tests/integration/test_report_objects.py `
  tests/integration/test_task_report_persistence.py -q

# 前端
Set-Location src/frontend/Vue3
$env:PATH="F:\Learningsoftware\node\versions\24.11.1;$env:PATH"
npm run test; npm run type-check; npm run build
```

---

## 11. 验收结论

### 11.1 对照验收标准

| 标准 | 结果 |
| --- | --- |
| 默认禁用安全降级 | ✅ |
| JSON Schema 校验 422 | ✅ |
| 技能级权限 403 | ✅ |
| 依赖缺失 503 | ✅ |
| 高风险 `approval_required` 且零副作用 | ✅ |
| 审计可追溯、脱敏 | ✅ |
| 真实 DuckDB 读技能成功 | ✅ |
| 前端清晰展示审批与审计 | ✅ |
| 全量回归通过 | ✅ |

### 11.2 结论

**Phase 3 Enterprise Skill Center 验收通过。**

- 单元 823、真实 PG 50+1 skip、MCP 10、API/SSE 43、Skill 14、前端 27 全部通过；
- ruff、type-check、build 通过；
- 工作区在提交后保持干净。

---

## 12. 下一步

进入 Phase 4：持久化审批队列（审批人、四眼原则、超时、恢复），并把当前 `BlockingApprovalGate` 替换为队列驱动的 `ApprovalGate`，同时保持 Skill 定义与执行引擎不变。

### 停止点

按用户指示，本阶段完成后不等待确认，直接进入下一阶段。
