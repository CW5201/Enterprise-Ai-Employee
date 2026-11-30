# Enterprise AI Employee 2.0 — 现状审计与升级方案（审计阶段）

> 审计日期：2026-11-30
> 审计对象：`F:\Demo\Enterprise-Ai-Employee-main\Enterprise-Ai-Employee-main`
> 审计阶段约束：本文件是审计与设计交付物。**未修改任何现有代码、配置或数据文件。**
> 实施必须在用户确认本方案后开始。

---

## 0. 审计结论摘要（先看这里）

### 0.1 项目真实基础

现有仓库是一个完成度较高的 **“企业分析型 AI Agent”**，不是空壳：

- LangGraph 固定分析流水线：Intent → Route → SQL/RAG/KG/Analysis → Answer → Claim/Evidence → Verification → Guard。
- Task-Adaptive Routing、Dense+BM25+RRF Hybrid RAG、BGE-Reranker、Text-to-SQL（DuckDB 只读）、Neo4j KG（预定义 Cypher）、多源证据融合、Claim-Evidence Verification 均已实现。
- 评估框架、487/480 条任务数据文件、实验报告、Vue3 工作台、SSE Trace、报告导出均已存在。
- 安全方面已有 SQL Guard、Cypher 模板白名单、SSE 证据投影/脱敏、工具白名单等局部能力。

### 0.2 与 2.0 目标的真实差距

2.0 要求的六个核心模块目前基本为 **未实现或仅部分实现**：

| 2.0 能力 | 当前真实状态 | 结论 |
|---|---|---|
| MCP Tool Center | 无 MCP Server/Client、无工具发现、无 MCP 审计 | 未实现 |
| Enterprise Skill Center | 无 Skill 定义/版本/依赖/审批/执行模型 | 未实现 |
| Workflow + Human-in-the-loop | 只有固定分析流水线；无业务工作流、无审批、无暂停/恢复/取消 | 未实现 |
| Persistent Task Center | Task/Report 均为进程内 `dict`；无 PostgreSQL/Redis/MinIO；`Checkpointer` 未接入且不兼容 LangGraph | 未实现 |
| Enterprise Security | 无登录、RBAC、部门隔离、Tool Permission、Prompt Injection 防护、持久审计 | 未实现/局部 |
| Agent Observability | 只有 contextvar 延迟表和内存 audit_log；无 token、成本、持久 Trace、OTel | 部分实现 |
| Model Gateway | 单模型 Qwen + 重试 + Pydantic 结构化校验；无多模型、Fallback、预算、成本 | 部分实现 |
| Docker Compose | `docker/docker-compose.yml` 的 `services: {}`，全部注释 | 未实现 |

### 0.3 必须先处理的阻塞性问题（Critical）

审计期间实际运行测试，发现以下会直接影响 2.0 实施的问题：

1. **当前代码在已安装的 LangGraph 0.3.34 下无法构建图。**
   - `build_graph()` 使用节点名 `intent`、`answer`、`route`，与 `AgentState` 的同名字段冲突。
   - 实际异常：`ValueError: 'intent' is already being used as a state key`
   - 影响：`create_app()` 无法完成、SSE/任务/报告相关测试大量 error。
   - 现有 `requirements.txt` 只写 `langgraph>=0.2`，没有上界或锁文件；CI/本地会漂移。

2. **基准数据与文档不一致，不能直接沿用“487 条”结论。**
   - `data/eval/enterprise_tasks.jsonl` 实际为 **480 条唯一记录**；README/docs/实验报告均写 487 条。
   - `data/eval/kg_eval.jsonl` 实际 **63 行 / 58 个唯一 id**，存在重复 id；文档写 58 条。
   - 在未重新生成、校验、重跑之前，不能把历史 487 条指标说成当前仓库可复现结果。

3. **运行所需数据/产物缺失。**
   - `data/runtime/wwi.duckdb` 不存在（被 `.gitignore` 排除）；`artifacts/` 不存在。
   - 结果：`test_enterprise_benchmark.py` 收集失败；`test_sql_executor_security.py` 等 8 个测试失败；Evaluation Center 读取不到 Phase 5 摘要。
   - `scripts/import_wwi.py` 依赖外部 WideWorldImporters 源数据；仓库内没有可直接运行的 Demo 数据库。

4. **`/api/chat` 会返回完整 evidence payload（含 SQL rows / chunk text）。**
   - SSE 路由做了 `_sanitize_evidence`，但一次性 `/api/chat` 直接 `ev.model_dump()`。
   - 这与会话/报告中的“用户安全投影”规则不一致，是升级前必须收敛的数据暴露面。

5. **仓库没有 `.git` 目录，无法用 Git 保护/回滚。**
   - 当前目录是解压后的工作副本，不是可提交的 Git 工作区。
   - 实施前必须建立版本控制或完整备份，否则“保护现有工作”没有技术保障。

### 0.4 现有测试基线（实测）

执行：

```bash
python -m pytest tests/unit -q -m "not slow" \
  --ignore=tests/unit/test_enterprise_benchmark.py
```

结果：

- **486 passed**
- **8 failed**
- **21 errors**
- 根因集中在：
  - LangGraph 节点名/state key 冲突（多数 error）；
  - 缺失 `data/runtime/wwi.duckdb`（SQL/安全测试）；
  - 缺失运行数据导致 graph 初始化失败。

完整全量收集还会因为 `test_enterprise_benchmark.py` 在 import 阶段打开 DuckDB 而直接失败。

---

## 1. 审计范围、方法与证据

### 1.1 审计范围

- 后端：`src/core`、`src/nodes`、`src/graph`、`src/tools`、`src/evaluation`、`src/api`。
- 前端：`src/frontend/Vue3`。
- 配置：`config/*.yaml`、`.env.example`、`requirements*.txt`、`pyproject.toml`。
- 数据：`data/eval/*.jsonl`、`data/knowledge_base`、`data/schemas`。
- 工程：`docker/`、`tests/`、`docs/`、`.github/workflows/ci.yml`。

### 1.2 方法

- 静态阅读全部核心模块与路由；
- 对数据文件做 JSONL 解析、唯一 ID 统计、分布统计；
- 实际执行单元测试并记录结果；
- 实际尝试 `build_graph()` 与 `create_app()`；
- 对前端路由、API 模块、页面做调用链核对；
- 对照 2.0 需求逐项做“已实现/未实现/部分实现”判定。

### 1.3 审计中**没有**做的事

- 没有修改任何源码、配置、数据；
- 没有新增依赖；
- 没有伪造或补写实验指标；
- 没有把历史文档中的数字当作当前可复现事实。

---

## 2. 现有功能清单（逐项核实）

### 2.1 已实现的能力

| 能力 | 代码位置 | 真实状态 | 说明 |
|---|---|---|---|
| LangGraph StateGraph | `src/graph/builder.py`、`src/core/state.py` | 已实现，但当前版本不兼容 | 阶段 3/4 可组合；当前 LangGraph 版本下节点名冲突 |
| Task-Adaptive Routing | `src/nodes/task_router.py`、`src/core/routing_types.py`、`src/core/routing_rules.py`、`config/routing_rules.yaml` | 已实现 | TaskProfile → 能力标志 → 候选工具 → RoutingDecision → execution_plan |
| 多工具执行 | `src/nodes/multi_tool_execution.py` | 已实现 | 按 `depends_on` 顺序执行；失败不覆盖成功结果；支持 sql/rag/kg/analysis |
| BGE-M3 Embedding | `src/core/embedder.py` | 已实现 | 支持真实模型与离线 fallback |
| Milvus 向量库 | `src/core/vector_store.py` | 已实现 | 真实 Milvus + fake 测试后端 |
| BM25 | `src/core/bm25_store.py` | 已实现 | 中英文混合 tokenizer，进程内索引 |
| RRF Hybrid Retrieval | `src/core/hybrid_retriever.py` | 已实现 | Dense + BM25 + RRF |
| BGE-Reranker | `src/core/reranker.py` | 已实现 | 默认 `enabled: false`；开启后真实模型不可用会抛错，不静默造假 |
| Text-to-SQL | `src/nodes/sql_execution.py`、`src/core/sql_executor.py`、`src/tools/sql_tool.py` | 已实现 | 只读 DuckDB；单语句、SELECT/WITH 白名单、禁止文件函数、超时中断、max rows |
| Neo4j KG | `src/tools/kg_tool.py`、`src/core/neo4j_client.py`、`src/core/cypher_validator.py` | 已实现 | 只允许预定义模板；禁止 LLM 任意 Cypher |
| 多源证据融合 | `src/nodes/answer_generation.py`、`src/core/evidence_adapter.py` | 已实现 | 统一 EvidenceItem；SQL/RAG/KG/analysis 证据进入同一空间 |
| Claim-Evidence Verification | `src/nodes/claim_extraction.py`、`src/nodes/evidence_collection.py`、`src/core/claim_verifier.py`、`src/nodes/verification.py`、`src/nodes/answer_guard.py` | 已实现 | Claim 抽取 → 证据链接 → 分层判定 → Guard 阻断/标注 |
| 评估框架 | `src/evaluation/*`、`scripts/run_*.py` | 已实现 | 指标、baseline、ablation、失败分析；历史产物被 gitignore |
| FastAPI API | `src/api/main.py`、`src/api/routes/*` | 已实现 | 16 个业务路由 + `/health` |
| SSE 流式执行 | `src/api/routes/chat_stream.py` | 已实现 | `task_started/routing/tool_started/tool_completed/verification/answer/guard/completed/error` |
| 报告生成/下载 | `src/tools/report_tool.py`、`src/api/routes/reports.py` | 已实现，但仅内存 | Markdown 报告；进程重启即丢失 |
| 前端工作台 | `src/frontend/Vue3` | 已实现 8 页 | Vue3 + TS + Element Plus + ECharts + Pinia；页面均调用真实 API |
| 工具白名单 | `config/tool_registry.yaml`、`src/core/tool_registry.py`、`src/tools/base.py` | 部分实现 | 有注册/校验/超时字段；权限、并行、成本治理未落地 |

### 2.2 已实现但存在明显限制的能力

| 能力 | 限制 |
|---|---|
| 工具注册 | YAML 声明 6 个工具，但 `default_registry()` 实际只注册 `sql` + `rag`；`kg/analysis/chart/report` 由节点直接实例化，不走统一注册表 |
| 工具审计 | `ToolRegistry.audit_log` 是内存 list，重启丢失；没有持久化、查询 API、审计 ID 关联 |
| 延迟观测 | `contextvars` 表 + `observe()`，只覆盖少数 stage；不记录 token、模型、工具级 span |
| 报告 | 只存内存，最多 200 条；无对象存储；无文件持久化 |
| 任务中心 | 只存内存，最多 200 条；无过滤/分页/取消/重试/审批；无任务事件表 |
| Chat 证据 | `/api/chat` 返回完整 payload；与 SSE 投影规则不一致 |
| 评估页面 | 只读取本地 `artifacts/phase5/*.json`；无运行入口、无任务化评测、无历史 run |
| 前端鉴权 | 无登录、无 token、无路由守卫、无用户/部门上下文 |

### 2.3 未实现的能力（2.0 核心）

- MCP Server 注册、发现、工具 Schema、权限控制、超时/重试、调用审计；
- Skill 定义/版本/输入输出 Schema/工具依赖/审批策略/失败策略；
- 业务工作流编排、多步骤执行、持久化、暂停/恢复/取消、失败重试、幂等；
- Human Approval 节点、审批队列、高风险操作阻断；
- PostgreSQL 持久化、LangGraph Postgres Checkpointer、Redis、MinIO；
- 登录、JWT/OIDC、RBAC、部门数据隔离、Tool Permission、PII 脱敏、Prompt Injection 防护、持久审计；
- 多模型 Gateway、按任务选模型、Fallback、Token 预算、成本统计；
- 完整 Agent Trace（节点/模型/工具/输入输出摘要/token/耗时/异常/重试/单任务成本）；
- Docker Compose 一键启动、前端 E2E、完整部署文档。

---

## 3. 现有 API 清单与兼容性分析

### 3.1 现有端点（共 17 个）

| 方法 | 路径 | 请求/响应 | 当前行为 | 兼容性风险 |
|---|---|---|---|---|
| POST | `/api/chat` | `{message, request_id?}` → `ChatResponse` | 同步跑完整 pipeline；返回 answer/evidence/tool_calls/verification/guard | 返回完整 evidence payload；新增鉴权会影响匿名调用 |
| POST | `/api/chat/stream` | 同上 → SSE | 逐节点事件；最终 `completed` 带证据投影 | 新增事件类型必须只增不改；旧前端需忽略未知事件 |
| POST | `/api/tasks` | `{question}` → `TaskOut` 201 | **同步执行**并写内存任务 | 改成异步会破坏现有调用语义 |
| GET | `/api/tasks` | → `TaskOut[]` | 全量、最新优先、无分页 | 增加分页需保持默认行为 |
| GET | `/api/tasks/{task_id}` | → `TaskOut` | 单任务 | 保持 UUID 字符串 id |
| GET | `/api/reports` | → `ReportOut[]` | 最新优先、无分页 | 增加分页/过滤需保持默认 |
| GET | `/api/reports/{id}` | → `ReportDetail` | 含 Markdown | 保持字段名 |
| GET | `/api/reports/{id}/download` | → text/markdown | 附件下载 | MinIO 代理后 URL 不变 |
| GET | `/api/knowledge/documents` | `q`, `department` → list | 扫描本地 KB | 加部门隔离后需保留原查询参数 |
| GET | `/api/knowledge/documents/{doc_id}` | → doc | 单文档元数据 | 保持 |
| GET | `/api/knowledge/documents/{doc_id}/content` | → `{content}` | 原始 Markdown | 需加权限/PII 策略 |
| GET | `/api/graph/entities` | `search`, `limit` → list | Neo4j 只读查询；离线返回空 | 保持空状态语义 |
| GET | `/api/graph/relations` | `entity`, `limit` → list | 同上 | 同上 |
| GET | `/api/analytics/summary` | → KPIs / `{available:false}` | DuckDB BI 聚合 | 加数据权限后需按部门过滤 |
| GET | `/api/analytics/trends` | → trends | 同上 | 同上 |
| GET | `/api/evaluation/summary` | → baseline/ablation/verification | 读取本地 artifacts | 无 artifacts 时 `available:false`；保持 |
| GET | `/health` | → 组件状态 | LLM/Embedding/Milvus/DuckDB | 可增加 postgres/redis/minio/mcp 字段 |

### 3.2 现有响应契约（必须保留）

`ChatResponse` 字段：

```text
request_id, answer, intent, route, sql, evidence[], tool_calls[], status,
latency{}, sources[], verification[], verification_summary{}, guard{}
```

`TaskOut` 字段：

```text
id, question, status, created_at, completed_at, latency_ms, route, answer
```

`ReportOut` 字段：

```text
id, title, question, request_id, created_at, format, content_chars,
evidence_count, supported_claims, unsupported_claims, conflicts
```

`ReportDetail` = `ReportOut + markdown`。

SSE 事件字段：

```text
type, timestamp, step, status, payload
```

### 3.3 API 兼容策略

原则：**旧 URL、旧字段、旧状态值不删除；新能力只做加法。**

1. **保留现有 17 个端点**，作为兼容层（legacy adapter）。
2. `ChatResponse` / `TaskOut` / `ReportOut` **只新增可选字段**：
   - `task_id?`、`trace_id?`、`workflow_run_id?`、`approval?`、`usage?`、`cost?`；
   - 旧客户端反序列化不受影响。
3. 状态枚举扩展而非替换：
   - 保留 `completed / failed / clarification`；
   - 新增 `pending / running / waiting_approval / paused / retrying / cancelled / rejected`。
   - 前端对未知状态必须安全降级（当前已用 `string` 类型，需补显示映射）。
4. `POST /api/tasks` 默认保持**同步语义**；新增异步入口：
   - `POST /api/tasks?mode=async` 或 `POST /api/workflows/runs`；
   - 异步任务返回 `202 + task_id`，不改变默认 201 行为。
5. 鉴权采用分阶段开关：
   - `EAE_AUTH_MODE=optional`（开发/兼容模式，匿名只读）；
   - `EAE_AUTH_MODE=required`（生产模式，所有写操作和敏感读操作必须登录）。
   - 默认值和迁移期行为必须在 README 明确，避免“升级后前端全 401”。
6. SSE 新增事件类型：
   - `workflow_step`、`approval_required`、`approval_decided`、`paused`、`resumed`、`cancelled`、`tool_retry`、`model_call`、`token_usage`。
   - 旧 `TasksView` 对未知事件必须忽略而不是报错；升级时补显式处理。
7. 错误码：
   - 保留 400/404/422/502；
   - 新增 401/403/409/429/503；
   - 统一错误体 `{detail, code?}`，不把堆栈/SQL/凭据返回前端。

### 3.4 建议新增 API（与旧 API 并存）

```text
# 认证与身份
POST   /api/auth/login
POST   /api/auth/refresh
POST   /api/auth/logout
GET    /api/auth/me

# 任务中心（持久化）
GET    /api/tasks?status=&department=&from=&to=&limit=&offset=
GET    /api/tasks/{id}/events
GET    /api/tasks/{id}/trace
POST   /api/tasks/{id}/cancel
POST   /api/tasks/{id}/retry

# MCP Tool Center
GET    /api/mcp/servers
POST   /api/mcp/servers
PATCH  /api/mcp/servers/{id}
POST   /api/mcp/servers/{id}/discover
POST   /api/mcp/servers/{id}/health
GET    /api/mcp/tools
POST   /api/mcp/tools/{tool}/invoke
GET    /api/mcp/invocations
GET    /api/mcp/invocations/{id}

# Skill Center
GET    /api/skills
POST   /api/skills
GET    /api/skills/{id}
POST   /api/skills/{id}/validate
POST   /api/skills/{id}/publish
POST   /api/skills/{id}/run
GET    /api/skill-runs/{id}

# Workflow + HITL
POST   /api/workflows
GET    /api/workflows
GET    /api/workflows/{id}
POST   /api/workflows/{id}/validate
POST   /api/workflows/{id}/runs
GET    /api/workflow-runs/{id}
GET    /api/workflow-runs/{id}/steps
POST   /api/workflow-runs/{id}/pause
POST   /api/workflow-runs/{id}/resume
POST   /api/workflow-runs/{id}/cancel
POST   /api/workflow-runs/{id}/retry
GET    /api/workflow-runs/{id}/events

# Human Approval
GET    /api/approvals?status=pending&role=
GET    /api/approvals/{id}
POST   /api/approvals/{id}/approve
POST   /api/approvals/{id}/reject

# Agent Trace / 成本
GET    /api/traces/{trace_id}
GET    /api/costs/summary?task_id=&department=&from=&to=

# Model Gateway
GET    /api/models
GET    /api/admin/model-routes
POST   /api/admin/model-routes
PATCH  /api/admin/model-routes/{id}

# Evaluation Center
POST   /api/evaluation/runs
GET    /api/evaluation/runs
GET    /api/evaluation/runs/{id}

# 系统管理
GET/POST/PATCH /api/admin/users
GET/POST/PATCH /api/admin/roles
GET/POST/PATCH /api/admin/departments
GET    /api/admin/audit-logs
```

---

## 4. 数据与存储现状

| 存储 | 当前用途 | 持久化 | 2.0 角色 |
|---|---|---|---|
| Milvus | 向量知识检索 | 外部服务（未随仓库启动） | 保持不变 |
| DuckDB | 业务数据 / Text-to-SQL / BI | 文件 `data/runtime/wwi.duckdb`（当前缺失） | 保持不变，增加 SQL 策略层 |
| Neo4j | 知识图谱 | 外部服务（未随仓库启动） | 保持不变 |
| 进程内 dict `_tasks` | 任务历史 | 否，重启丢失，最多 200 | 迁移到 PostgreSQL |
| 进程内 dict `_reports` | 报告 | 否，重启丢失，最多 200 | 元数据 PostgreSQL + Markdown MinIO |
| `ToolRegistry.audit_log` | 工具调用审计 | 否，仅进程内 | PostgreSQL 持久化审计 |
| `src/graph/checkpointer.py` | 声称的任务状态持久化 | 文件 JSON | **未被 builder 使用，且接口不是 LangGraph 的 `BaseCheckpointSaver` 契约**；应替换为 `AsyncPostgresSaver`，不要在其上继续扩展 |
| `artifacts/` | 评估摘要 | 被 `.gitignore` 排除 | 评估 run 元数据入 PostgreSQL；大产物入 MinIO |

### 4.1 数据文件实测

| 文件 | 行数/唯一 ID | 文档声明 | 问题 |
|---|---:|---:|---|
| `enterprise_tasks.jsonl` | 480 / 480 | 487 | 数量不一致 |
| `routing_eval.jsonl` | 100 / 100 | 100 | 一致 |
| `verification_eval.jsonl` | 120 / 120 | 120 | 一致 |
| `retrieval_eval.jsonl` | 56 / 56 | 56 | 一致 |
| `kg_eval.jsonl` | 63 / **58** | 58 | 5 条重复 id（如 `kg-rq-006`） |
| `hybrid_eval.jsonl` | 10 / 10 | 10 | 一致 |

`enterprise_tasks.jsonl` 分布（实测）：

- task_type：`structured_lookup 276`、`knowledge_lookup 82`、`multi_source_analysis 32`、`relationship_query 31`、`aggregation 26`、`statistical_analysis 10`、`report_generation 10`、`comparison 6`、`ambiguous_task 5`、`trend_analysis 2`。
- expected_route：`kg 175`、`sql 173`、`rag 82`、`multi_tool 45`、`clarification 5`。
- 值得复核：`structured_lookup` 有 144 条期望路由为 `kg`（期望工具仅 `kg`）；关系型任务只有 31 条，但 `kg` 路由有 175 条。这不是已证实的错误，但说明 benchmark 的标签口径需要人工复核后再作为 2.0 的回归基线。

**纪律：在重新生成/校验并重跑之前，不得对外引用“487 条当前可复现指标”。**

---

## 5. 依赖清单

### 5.1 后端运行依赖（`requirements.txt`）

```text
langgraph>=0.2
langchain-core>=0.3
fastapi>=0.115
uvicorn[standard]>=0.32
pydantic>=2.9
pydantic-settings>=2.6
sse-starlette>=2.1
httpx>=0.27
pymilvus>=2.4
neo4j>=5.25
duckdb>=1.1
pandas>=2.2
numpy>=1.26
sentence-transformers>=3.2
rank-bm25>=0.2.2
PyYAML>=6.0
```

### 5.2 开发依赖

```text
pytest>=8.3
pytest-asyncio>=0.24
coverage>=7.6
ruff>=0.7
mypy>=1.13
types-PyYAML>=6.0
```

### 5.3 前端依赖

```text
vue 3.5.x, typescript 5.8.x, vite 7.x, vue-router 4.5.x,
element-plus 2.10.x, pinia 3.x, echarts 5.5.x, axios 1.13.x,
vitest 5.x, vue-tsc 2.2.x, eslint 9.x
```

### 5.4 依赖问题

1. **无锁文件/无上界**：实际安装到 `langgraph 0.3.34` 即触发阻塞性兼容问题。
2. `pyproject.toml` 的 `dependencies = []`，`pip install .` 不会安装运行依赖；`packages = ["src"]` 也未用 `find` 发现子包。CI 目前靠 `requirements.txt` 绕过，但 Docker/发布需要修。
3. 无 PostgreSQL/Redis/MinIO/MCP/OTel/Alembic 依赖。
4. 前端 `node_modules` 不存在，当前环境也没有 Node/npm；前端测试与构建无法在本机直接复现。

### 5.5 2.0 建议新增依赖（需确认版本并锁）

```text
# Persistence
sqlalchemy[asyncio]>=2.0
asyncpg>=0.29
alembic>=1.13
langgraph-checkpoint-postgres>=2.0
redis>=5.0
minio>=7.2

# Security
pyjwt>=2.9            # 或 python-jose；二选一
argon2-cffi>=23.1
sqlglot>=25.0         # SQL AST 校验/策略

# MCP
mcp>=1.0              # 官方 Python SDK，需锁定

# Observability
opentelemetry-api>=1.27
opentelemetry-sdk>=1.27
opentelemetry-exporter-otlp>=1.27
# 可选：langfuse>=2.x（自托管或云）

# Worker（Redis 协调）
arq>=0.26             # 轻量；也可评估 taskiq/celery
```

---

## 6. 目标架构（2.0）

### 6.1 运行时拓扑

```text
Vue3 Workbench (Vite / Nginx)
        │ HTTPS + JWT
        ▼
FastAPI API Gateway
  ├─ Auth / RBAC / Department Scope
  ├─ Task Center API
  ├─ MCP Tool Center API
  ├─ Skill Center API
  ├─ Workflow / Approval API
  ├─ Agent Trace / Cost API
  └─ SSE / Event Stream
        │
        ├──────────────► PostgreSQL
        │                 users/roles/permissions/departments
        │                 tasks/task_events/workflow_runs/steps
        │                 approvals/tool_invocations/model_calls/audit_logs
        │                 LangGraph checkpoints
        │
        ├──────────────► Redis
        │                 cache / locks / idempotency / worker queue
        │
        ├──────────────► MinIO
        │                 report markdown / exports / artifacts
        │
        ├──────────────► MCP Client Manager ──► MCP Servers
        │                 database / filesystem / task / email / calendar
        │
        ├──────────────► Model Gateway ──► LLM providers (Qwen + fallback)
        │
        └──────────────► Existing analysis core
                          LangGraph pipeline: Intent→Route→SQL/RAG/KG/Analysis
                          →Evidence→Verification→Guard
```

### 6.2 分层原则

1. **不推翻现有分析图**：`src/graph/builder.py` 仍是“分析能力”的实现；2.0 的 Workflow Runtime 调用它作为一个能力节点。
2. **执行与展示分离**：所有业务执行由 worker + durable checkpoint 驱动；API 只负责接收、查询、审批、推送事件。
3. **权限在执行层强制**：不是只在前端隐藏按钮；工具调用、SQL、文件、邮件、审批都在后端校验。
4. **一切副作用可审计、可幂等**：工具调用、审批、报告写入、邮件发送都有 `idempotency_key` 和审计记录。
5. **旧 API 是兼容层**：旧路径保持，内部改为 repository；不要求前端一次性重写。

### 6.3 模块划分（新增）

```text
src/
  auth/                 # JWT/OIDC, password hashing, current_user
  security/             # RBAC, department scope, policy engine, PII redaction,
                        # prompt-injection guard, SQL policy
  persistence/          # SQLAlchemy models, repositories, Alembic migrations
  mcp/                  # MCP client manager, server registry, discovery,
                        # invocation gateway, permission + audit
  skills/               # skill schema, registry, validator, built-in skills
  workflow/             # workflow definitions, runtime, state machine,
                        # checkpointer integration, approval, idempotency
  models/               # Model Gateway, provider adapters, routing, budgets, cost
  observability/        # OTel spans, trace persistence, cost aggregation
  workers/              # Redis/ARQ worker entrypoints
```

---

## 7. 数据库 Schema 与迁移方案

### 7.1 PostgreSQL 表设计（首版）

> 所有表使用 UUID 主键（除审计/事件用 bigserial），时间统一 `timestamptz`，JSON 用 `jsonb`。
> 所有业务表带 `department_id`；跨部门访问只能通过显式 `admin` 权限。

#### 组织与权限

```text
departments
  id uuid pk, code text unique, name text, parent_id uuid null,
  path text, created_at timestamptz

users
  id uuid pk, username text unique, email text unique, password_hash text,
  display_name text, department_id uuid fk, status text,
  is_superuser bool, created_at timestamptz, last_login_at timestamptz

roles
  id uuid pk, code text unique, name text, description text, is_system bool

permissions
  id uuid pk, code text unique, resource text, action text, description text

role_permissions
  role_id uuid fk, permission_id uuid fk, pk(role_id, permission_id)

user_roles
  user_id uuid fk, role_id uuid fk, pk(user_id, role_id)
```

#### 任务与事件

```text
tasks
  id uuid pk, request_id text unique, parent_task_id uuid null,
  user_id uuid fk, department_id uuid fk,
  title text, question text, task_type text, route text, status text,
  priority int default 0, input jsonb, output jsonb, error jsonb,
  trace_id text, idempotency_key text,
  created_at timestamptz, started_at timestamptz, completed_at timestamptz,
  updated_at timestamptz
  unique(idempotency_key)

task_events
  id bigserial pk, task_id uuid fk, seq bigint,
  event_type text, node text, status text, payload jsonb,
  trace_id text, created_at timestamptz
  unique(task_id, seq)
```

#### 工作流与审批

```text
workflow_definitions
  id uuid pk, key text, name text, version int, definition jsonb,
  status text, created_by uuid fk, created_at timestamptz
  unique(key, version)

workflow_runs
  id uuid pk, task_id uuid fk, definition_id uuid fk,
  status text, current_step text, context jsonb,
  checkpoint_thread_id text, created_at timestamptz,
  updated_at timestamptz, completed_at timestamptz

workflow_steps
  id uuid pk, run_id uuid fk, step_key text, step_type text,
  tool_name text, status text, attempt int, max_attempts int,
  input jsonb, output jsonb, error jsonb, idempotency_key text,
  started_at timestamptz, completed_at timestamptz
  unique(run_id, step_key, attempt)

approvals
  id uuid pk, run_id uuid fk, step_id uuid fk, task_id uuid fk,
  risk_level text, status text, requested_by uuid fk,
  assigned_role text, reason text, payload jsonb,
  decided_by uuid fk, decided_at timestamptz, comment text,
  expires_at timestamptz, created_at timestamptz
```

#### MCP 工具中心

```text
tool_servers
  id uuid pk, name text unique, transport text, endpoint text,
  auth_ref text, status text, config jsonb, last_seen_at timestamptz,
  created_at timestamptz

tool_definitions
  id uuid pk, server_id uuid fk, name text, version text,
  description text, input_schema jsonb, output_schema jsonb,
  permissions jsonb, risk_level text, timeout_seconds int,
  retry_policy jsonb, enabled bool
  unique(server_id, name, version)

tool_invocations
  id uuid pk, task_id uuid fk, run_id uuid fk, step_id uuid fk,
  tool_name text, server_id uuid fk, status text, attempt int,
  input_redacted jsonb, output_redacted jsonb, error_code text,
  latency_ms int, trace_id text, idempotency_key text, created_at timestamptz
```

#### Skill Center

```text
skills
  id uuid pk, key text, name text, version int, description text,
  input_schema jsonb, output_schema jsonb, tool_dependencies jsonb,
  steps jsonb, permissions jsonb, approval_policy jsonb,
  failure_policy jsonb, enabled bool, created_at timestamptz
  unique(key, version)

skill_runs
  id uuid pk, skill_id uuid fk, task_id uuid fk, run_id uuid fk,
  status text, input jsonb, output jsonb,
  created_at timestamptz, completed_at timestamptz
```

#### Model Gateway

```text
model_providers
  id uuid pk, code text unique, name text, base_url text,
  secret_ref text, enabled bool

model_definitions
  id uuid pk, provider_id uuid fk, model_key text, display_name text,
  context_window int, input_cost_per_mtok numeric,
  output_cost_per_mtok numeric, capabilities jsonb, enabled bool

model_routes
  id uuid pk, task_type text, agent_node text,
  primary_model_id uuid fk, fallback_model_ids jsonb,
  max_tokens int, budget_usd numeric, timeout_seconds int,
  retry_policy jsonb, enabled bool

model_calls
  id uuid pk, task_id uuid fk, trace_id text, node text,
  model_id uuid fk, provider text, prompt_tokens int,
  completion_tokens int, total_tokens int, cost_usd numeric,
  latency_ms int, status text, fallback_from text,
  request_digest text, created_at timestamptz
```

#### 报告、审计、幂等

```text
report_objects
  id uuid pk, task_id uuid fk, bucket text, object_key text,
  content_type text, size_bytes bigint, sha256 text, created_at timestamptz

audit_logs
  id bigserial pk, trace_id text, actor_id uuid, actor_type text,
  action text, resource_type text, resource_id text,
  department_id uuid, ip text, user_agent text,
  before jsonb, after jsonb, result text,
  prev_hash text, hash text, created_at timestamptz

idempotency_keys
  key text, scope text, request_hash text,
  response_status int, response_body jsonb, task_id uuid,
  created_at timestamptz, expires_at timestamptz
  unique(key, scope)

outbox_events
  id bigserial pk, aggregate_type text, aggregate_id uuid,
  event_type text, payload jsonb, status text,
  created_at timestamptz, published_at timestamptz
```

LangGraph 持久化表由 `langgraph-checkpoint-postgres` 管理（`checkpoints`、`checkpoint_blobs`、`checkpoint_writes`、`checkpoint_migrations`），不要手写。

### 7.2 索引

```text
tasks(department_id, created_at desc)
tasks(status)
tasks(user_id, created_at desc)
task_events(task_id, seq)
workflow_runs(task_id)
workflow_runs(status)
workflow_steps(run_id, step_key)
approvals(status, assigned_role, created_at)
tool_invocations(task_id, created_at desc)
tool_invocations(server_id)
model_calls(task_id, created_at desc)
audit_logs(created_at desc)
audit_logs(actor_id, created_at desc)
```

### 7.3 迁移步骤

1. **建立基线**：新增 Alembic，生成 `0001_initial`；只创建新表，不碰 DuckDB/Milvus/Neo4j。
2. **Repository 抽象**：
   - `TaskRepository`、`ReportRepository`、`AuditRepository`、`ToolRegistryRepository`、`ApprovalRepository`；
   - `Memory*`（测试/默认）+ `Postgres*`（生产）。
3. **双写期**：`EAE_PERSISTENCE=dual`，旧内存写 + 新 Postgres 写；读优先 Postgres，失败回退内存。
4. **切换**：`EAE_PERSISTENCE=postgres`；旧内存实现仅测试使用。
5. **历史数据**：当前仓库没有可迁移的持久任务/报告数据；若升级一个正在运行的实例，先加 `GET /api/admin/export` 导出内存数据，再导入 Postgres。
6. **报告对象**：新报告写 MinIO + `report_objects`；`GET /api/reports/{id}/download` 从 MinIO 代理，旧内存 Markdown 作为回退。
7. **Checkpointer**：仅对新的 workflow run 启用 `AsyncPostgresSaver`；旧分析任务默认无 checkpointer，保持兼容。
8. **回滚**：保留 `EAE_PERSISTENCE=memory` 开关；Alembic downgrade 只删新表；MinIO 对象不删。
9. **校验**：迁移后跑 `count/checksum`、任务读写、报告下载、审批恢复、重启恢复测试。

### 7.4 Redis / MinIO 约定

Redis：

```text
eae:cache:analytics:{hash}
eae:lock:task:{task_id}
eae:lock:workflow:{run_id}
eae:idem:{scope}:{key}
eae:queue:workflow
eae:stream:task:{task_id}
```

MinIO：

```text
bucket: eae-reports
  reports/{department_id}/{task_id}/{report_id}.md
  exports/{department_id}/{task_id}/{export_id}.json
bucket: eae-artifacts
  evaluation/{run_id}/...
```

---

## 8. 前后端改造清单

### 8.1 后端改造

| 模块 | 工作 |
|---|---|
| 兼容修复 | 解决 LangGraph 节点名/state key 冲突；锁定依赖；修复 `create_app()` |
| 鉴权 | JWT 登录、刷新、登出、当前用户；OIDC-ready；开发环境种子管理员 |
| RBAC | 角色/权限/部门；装饰器/依赖注入；API + repository 双层校验 |
| 数据隔离 | task/report/tool/approval 按 `department_id` 过滤；admin 可跨部门 |
| Task Center | Postgres repository；事件表；分页/过滤/取消/重试；重启恢复 |
| Report Center | Postgres 元数据 + MinIO 对象；下载代理；保留旧字段 |
| MCP | Server 注册/发现/健康检查；工具 Schema；权限；调用状态；超时/重试/熔断；审计 |
| Skill | Schema/版本/发布/校验；内置 4 个 Skill；执行器 |
| Workflow | 定义/校验/运行；状态机；pause/resume/cancel/retry；幂等；审批 |
| Approval | 审批队列、角色分配、通过/拒绝、过期；高风险阻断 |
| Model Gateway | 多 provider/model；路由；fallback；token 预算；成本；结构化校验 |
| Observability | OTel span；`model_calls`/`tool_invocations`/`task_events`；Trace API；成本聚合 |
| Security | SQL AST 策略；Prompt Injection 防护；PII 脱敏；审计；限流 |
| Evaluation | 评测 run 任务化；结果持久化；保留旧 summary |
| 工程 | `pyproject` 依赖修复；锁文件；Dockerfile；Compose；迁移脚本；健康检查 |

### 8.2 前端改造

保留 Vue3 + TypeScript + Element Plus + ECharts + Pinia。

| 页面 | 改造 |
|---|---|
| `/login` | 新增登录页；token 存储；401 刷新/跳转 |
| `/dashboard` | 工作台：系统健康 + 待办审批 + 最近任务 + 成本概览 |
| `/tasks` | Task Center：持久列表、过滤、分页、详情、事件时间线、取消/重试、审批状态 |
| `/tools` | MCP Tool Center：Server 列表/注册/发现/健康；工具 Schema；权限；测试调用；调用审计 |
| `/skills` | Skill Center：目录、版本、输入输出 Schema、依赖、权限、审批策略、运行 |
| `/workflows` | Workflow 列表 + Designer；步骤编辑、依赖、审批节点、校验、dry-run、发布 |
| `/approvals` | 审批队列；风险等级；通过/拒绝；审批历史；四眼原则提示 |
| `/traces` | Agent Trace：节点/模型/工具瀑布图；输入输出摘要；token/耗时/成本；异常/重试 |
| `/evaluation` | Evaluation Center：历史 run、触发评测、进度、指标、失败案例；保留旧摘要 |
| `/admin` | 用户/角色/部门/模型路由/工具权限/审计日志 |
| 全局 | Auth store、路由守卫、部门上下文、请求拦截器、错误码处理、未知 SSE 事件安全忽略 |

### 8.3 前端不能做的事

- 不能只做静态页面/假数据；所有列表、详情、执行、审批必须调用真实后端。
- 不能在前端做权限判断作为唯一防线；后端必须再校验。
- 不能把 token、SQL、邮件内容、PII 打进 console 或 URL。

---

## 9. 分阶段开发计划

> 每个阶段都必须有可运行的端到端路径，不允许“先堆页面后接后端”。
> 每个阶段结束运行：unit + integration + contract + E2E（适用时）+ 迁移测试。

### Phase 0 — 稳定化与可复现基线（必须先做）

交付：

- 修复 LangGraph 兼容性：节点名改为 `intent_understanding`、`supervisor_route`、`answer_generation` 等，SSE 事件映射保持旧事件类型；或锁定兼容版本。推荐“改节点名 + 锁版本”双保险。
- 锁定 Python/前端依赖（lock/constraints），修复 `pyproject` 依赖与打包。
- 生成/恢复 `data/runtime/wwi.duckdb` 与 Demo 数据；补 `artifacts` 生成脚本或明确“需先运行评测”。
- 处理 480/487、kg 重复 id：重新生成/校验 benchmark，记录 dataset hash；不修改历史 GT 前先人工确认。
- 加 `GET /api/admin/export`（内存导出）作为升级保护。
- 建立 Git 仓库/备份与基线 tag。

验收：

- `pytest` 全绿（无 runtime 数据时用 skip 标记，不得假装通过）。
- `python -c "create_app()"` 成功。
- 现有 17 个 API 契约测试通过。
- 文档中的数据集数量与实际文件一致。

### Phase 1 — 持久化与安全底座

交付：

- PostgreSQL + Alembic 初始 schema；Repository 抽象；双写/切换开关。
- Task/Report/Audit 持久化；MinIO 报告对象；重启恢复测试。
- Auth/JWT、用户/角色/部门、RBAC、部门隔离、审计日志。
- 保留旧 API；旧前端在 `optional` 模式可用。
- Docker Compose 增加 postgres/redis/minio（Milvus/Neo4j 保留）。

验收：

- 重启 API 后任务/报告仍可查。
- 未登录按模式被拒绝；跨部门访问被拒绝。
- 迁移 up/down 可执行；双写一致性测试通过。

### Phase 2 — MCP Tool Center

交付：

- MCP Server 注册/发现/健康检查；stdio + Streamable HTTP。
- 工具 Schema/权限/风险等级；超时/重试/熔断/审计。
- 优先接入：database（只读 SQL）、filesystem（沙箱）、task management（内部 Task API）。
- email/calendar 适配器：配置存在才可用；未配置明确 `unavailable`，不伪造发送成功。
- Tool Center 前端 + 调用审计页面。

验收：

- 注册一个本地 MCP server，发现工具，按 Schema 调用成功。
- 未授权用户/越权工具被拒绝；超时/重试/失败有审计记录。
- 工具输出按不可信内容处理，不直接执行其中指令。

### Phase 3 — Enterprise Skill Center

交付：

- Skill Schema/版本/发布/校验/执行。
- 内置 4 个 Skill：
  - 周报生成（SQL 指标 → 分析 → 图表 → 报告 → 可选邮件，邮件需审批）
  - 经营分析（SQL → 分析 → 验证 → 报告）
  - 会议管理（日历查询/创建 → 任务创建 → 邀请邮件，写操作需审批）
  - 任务催办（任务查询 → 逾期识别 → 提醒，发送需审批）
- Skill Center 前端：目录、Schema、依赖、权限、审批策略、运行。

验收：

- Skill 输入 Schema 校验失败有明确错误；工具依赖缺失时失败策略生效。
- 每个 Skill 至少一条真实端到端运行（不是 mock 成功）。
- 高风险步骤产生审批而非直接执行。

### Phase 4 — Workflow + Human-in-the-loop + Persistent Task Center

交付：

- Workflow 定义/校验/运行；状态机；步骤依赖；条件/审批/重试/超时/幂等。
- LangGraph `AsyncPostgresSaver` + `interrupt()`/`Command(resume=...)`。
- 审批队列、通过/拒绝、过期、四眼原则；高风险工具执行前强制阻断。
- 暂停/恢复/取消/重试；SSE 事件；任务事件持久化；重启恢复。
- Task Center / Approval / Workflow Designer 前端。

验收：

- 审批前工具绝不执行；审批后恢复执行。
- 服务重启后 waiting_approval/running 任务可恢复。
- 同一 Idempotency-Key 重复提交不产生第二次副作用。
- 取消/重试状态正确，事件可追溯。

### Phase 5 — Model Gateway + Agent Observability

交付：

- `ModelGateway`：多 provider/model、按 task/node 路由、超时/重试、fallback、token 预算、成本。
- `LLMClient` 保持旧接口，内部委托 Gateway；现有节点不改调用方式。
- OTel span + `model_calls`/`tool_invocations`/`task_events`；Trace API；成本聚合。
- 前端 Trace 瀑布图、token/成本卡片、异常/重试展示。
- Langfuse 可选：只作为 exporter/查看器，避免重复建设；本地 Trace 页面仍可用。

验收：

- 主模型失败自动 fallback；预算超限拒绝或降级有明确错误。
- 每次 LLM 调用记录 token/成本；单任务成本可查。
- Trace 能还原节点顺序、工具调用、重试与异常。

### Phase 6 — 安全加固与 Evaluation Center

交付：

- SQL AST 策略（sqlglot）+ 表/列白名单 + 部门谓词 + 查询预算。
- Prompt Injection 防护：内容边界、指令层级、工具输出不可信、输出 Schema 校验、工具白名单、写操作审批。
- PII 脱敏：日志/SSE/报告/导出统一策略；修复 `/api/chat` 完整 rows 暴露。
- 限流、审计哈希链、敏感配置加密引用。
- Evaluation Center：评测 run 任务化、持久化、进度、指标、失败案例。
- 安全测试：越权、审批绕过、注入、SQL 逃逸、敏感信息泄漏。

验收：

- 权限矩阵测试全通过；审批不可绕过。
- 注入样例不能改变工具白名单/审批策略。
- 报告与导出不含未授权 PII。

### Phase 7 — 部署、E2E、文档与 Demo

交付：

- Docker Compose 一键启动：postgres/redis/minio/milvus/neo4j/api/worker/frontend（可选 otel/langfuse profile）。
- Dockerfile（API/worker/frontend）、健康检查、卷、初始化、种子数据。
- Playwright E2E：登录 → 运行任务 → 审批 → 恢复 → Trace → 报告下载。
- README/架构图/部署说明/Demo 数据/升级迁移说明。
- CI：lint/type/test/integration/E2E（服务容器）。

验收：

- 全新机器 `docker compose up -d` 后按 README 可完成一条带审批的真实业务链路。
- 所有旧 API 契约测试通过；前端构建/类型检查通过。
- 评测报告由 runner 生成，带 dataset hash、commit、配置，不手写指标。

---

## 10. 测试策略与验收门禁

### 10.1 测试分层

| 层 | 内容 |
|---|---|
| Unit | 现有 47 个测试文件继续；新增 auth/RBAC/policy/idempotency/redaction/schema 测试 |
| Contract | 17 个旧 API 的请求/响应/状态码/SSE 帧快照；确保只增不改 |
| Integration | Postgres/Redis/MinIO/MCP/Workflow/审批/恢复；使用 Testcontainers 或 Compose |
| E2E | Playwright：登录、任务、审批、恢复、Trace、报告下载、权限拒绝 |
| Migration | Alembic up/down、双写一致性、重启恢复 |
| Security | 越权矩阵、审批绕过、SQL 注入/逃逸、Prompt Injection、PII 泄漏 |
| Evaluation | 固定 dataset hash + 配置 + commit；离线/在线明确区分 |

### 10.2 门禁规则

- 任何阶段不得减少现有测试覆盖；
- 旧 API 契约测试失败即阻断；
- 审批/幂等/恢复测试失败即阻断；
- 数据集数量与文档不一致即阻断发布；
- 不允许用 mock 成功替代真实工具执行（MCP/邮件/日历未配置时必须显示 unavailable）。

---

## 11. 潜在风险

| # | 风险 | 严重度 | 证据/原因 | 缓解 |
|---|---|---|---|---|
| 1 | 当前 LangGraph 版本下无法构图 | Critical | 实测 `ValueError: 'intent' is already being used as a state key` | 节点改名 + 锁定版本 + 契约测试 |
| 2 | 487/480 与 kg 重复 id | High | 实测 480 唯一记录；kg 63 行/58 id | 重新生成/校验；dataset hash；不引用旧指标 |
| 3 | 缺少 runtime DB/artifacts | High | `data/runtime/wwi.duckdb` 不存在；`artifacts/` 不存在 | Demo 数据脚本/导入说明；测试 skip 标记；CI 构建数据 |
| 4 | 内存任务/报告重启丢失 | High | `_tasks`/`_reports` dict | PostgreSQL + MinIO；重启恢复测试 |
| 5 | HITL 与同步 SSE/线程模型冲突 | High | 当前 SSE 由同步 generator 驱动；无 checkpointer | worker + AsyncPostgresSaver + 事件表 + Last-Event-ID |
| 6 | 审批可被绕过 | High | 当前无审批层 | 执行层强制审批；不允许 UI 直接调用工具 |
| 7 | 工具副作用重复 | High | 当前无幂等 | `Idempotency-Key` + 唯一约束 + outbox |
| 8 | MCP 供应链/SSRF/凭据风险 | High | 新引入远程 server | allowlist、mTLS/凭据引用、沙箱、网络出口限制 |
| 9 | 部门数据隔离难 | High | DuckDB 现有表无部门维度 | 部门映射/视图/策略谓词；无映射时拒绝而非放行 |
| 10 | `/api/chat` PII 暴露 | High | 实测 `ev.model_dump()` 含 payload | 统一证据投影与脱敏 |
| 11 | Prompt Injection | Medium-High | 工具输出进入 LLM | 内容边界、不可信标记、工具白名单、输出校验、写操作审批 |
| 12 | 成本失控 | Medium | 无 token/预算 | Gateway 预算、限流、告警、离线模式不计入真实指标 |
| 13 | Compose 资源占用大 | Medium | Milvus+Neo4j+PG+Redis+MinIO | profiles、资源限制、轻量开发模式 |
| 14 | 无 Git/无回滚 | Medium | 无 `.git` | 实施前 `git init` + 基线 tag + 备份 |
| 15 | 前端工具链缺失 | Medium | 无 node/npm/node_modules | CI 安装 Node；本地环境准备 |
| 16 | 旧 Checkpointer 不兼容 | Medium | 接口不是 LangGraph `BaseCheckpointSaver` | 替换为官方 PostgresSaver，不继续扩展旧类 |
| 17 | 依赖无锁导致漂移 | High | 实测 langgraph 0.3.34 | lock/constraints + CI 固定版本 |

---

## 12. 待确认决策（进入实施前需要用户确认）

1. **鉴权方式**：本地 JWT + 角色（推荐，简单可控）还是接企业 OIDC/SSO？是否保留 `EAE_AUTH_MODE=optional` 兼容期？
2. **MCP 范围**：首版只做 stdio + Streamable HTTP？是否允许远程第三方 server？邮件/日历用 SMTP/IMAP/CalDAV 还是先做“未配置不可用”的适配器？
3. **Observability**：是否自托管 Langfuse？还是只用 OTel + 本地 Trace 页面（推荐先 OTel + 本地页面，Langfuse 可选）？
4. **Workflow Designer 复杂度**：首版用表单/列表式 DAG（推荐，稳定）还是引入 Vue Flow 做拖拽画布？
5. **数据隔离口径**：DuckDB 数据没有部门维度，是按“部门→允许的数据域/表”映射，还是先只用角色级数据域？
6. **基准修复**：是否允许重新生成 `enterprise_tasks.jsonl` 到 487 条并修复 kg 重复 id？这会改变历史指标的可比性，必须明确。
7. **部署目标**：单机 Docker Compose 即可，还是需要后续 K8s？资源上限（Milvus/Neo4j/Postgres 同时启动）是多少？
8. **高风险操作清单**：邮件发送、日历写入、文件写入、任务创建/修改、SQL 写操作（当前只读）中，哪些必须强制审批？

---

## 13. 审计交付物与下一步

本文件是第一阶段交付物。建议下一步：

1. 用户确认第 12 节的决策；
2. 先执行 Phase 0（稳定化），拿到全绿基线与可复现数据；
3. 再按 Phase 1 → 7 渐进实施，每个阶段提交可运行版本与测试报告。

在确认前，不修改现有代码。
