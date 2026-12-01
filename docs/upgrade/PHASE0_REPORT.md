# Phase 0 稳定化收口报告

> 范围：仅 Phase 0（缺陷修复、LangGraph 兼容、数据暴露、Benchmark/数据校准、依赖与打包、测试恢复）。
> 未实现任何 2.0 功能：没有 MCP Tool Center、Skill Center、Workflow Designer、审批模块、
> 新前端页面、架构重写或 Vue 技术栈替换。
>
> 执行日期：2026-11-30 ~ 2026-12-01
> 结论：Phase 0 范围内可执行的修复与验证已完成；未执行的项目在本文中明确列为“未运行”，
> 不计入通过数。

---

## 1. 保护措施与基线

| 项目 | 记录 |
|---|---|
| 完整备份 | `F:\Demo\Enterprise-Ai-Employee-main\Enterprise-Ai-Employee-main_backup_phase0_20261130_202638`（373 个文件） |
| Git 初始化 | 已建立本地仓库，分支 `main` |
| 基线提交 | `9986934 chore: baseline before Phase 0 stability fixes` |
| 原始数据快照 | `data/eval/archive/phase0_20261130/`（enterprise_tasks / kg_eval） |
| 运行时数据 | `data/runtime/wwi.duckdb`（被 `.gitignore` 排除，按脚本重建） |
| 评估产物 | `artifacts/phase5/baseline_ablation_summary.json` 已显式入库；其余大产物仍 gitignored |

`git` 不在 PATH，全部命令使用
`C:\Users\15018\AppData\Local\github-copilot-git-2.56.0-2\cmd\git.exe`。

---

## 2. 修复前问题与根因

### 2.1 原始测试基线（在基线提交的临时 worktree 中复现）

命令：

```bash
python -m pytest tests/unit -q -m "not slow" \
  --ignore=tests/unit/test_enterprise_benchmark.py
```

结果：**486 passed, 8 failed, 21 errors**；另有 `test_enterprise_benchmark.py`
在收集阶段直接失败。

### 2.2 8 个失败逐项分析

| # | 失败测试 | 直接现象 | 根因 | 修复 |
|---|---|---|---|---|
| 1 | `test_intent_ambiguity.py::test_metric_question_routes_end_to_end["统计最近三个月的销售额"]` | `DigitalEmployee(...).run()` 初始化即抛错 | LangGraph 节点名 `intent` 与 `AgentState.intent` 字段同名 | 重命名内部节点，保留状态字段 |
| 2 | `test_intent_ambiguity.py::test_metric_question_routes_end_to_end["2025 年相对 2024 年…增长率是多少？"]` | 同上 | 同上 | 同上 |
| 3 | `test_phase6_stream_evidence.py::test_answer_node_receives_the_executed_tool_output` | `build_graph()` 抛 `ValueError` | 同上（`intent` / `answer` 节点名冲突） | 同上 |
| 4 | `test_phase6_stream_evidence.py::test_evidence_is_not_double_appended` | 同上 | 同上 | 同上 |
| 5 | `test_phase6_stream_evidence.py::test_answer_sources_survives_the_graph` | 同上 | 同上 | 同上 |
| 6 | `test_sql_executor_security.py::TestExecutorRobustness::test_execute_reports_the_statement_it_failed_on` | 错误 details 只有 `db_path`，没有失败的 SQL | `data/runtime/wwi.duckdb` 不存在，执行器在打开阶段就失败，尚未走到 SQL 执行 | 用真实脚本重建数据库 |
| 7 | `test_sql_executor_security.py::TestExecutorRobustness::test_timeout_is_real_not_a_blocking_shutdown` | `connect()` 直接抛“Database file not found” | 同上 | 同上 |
| 8 | `test_sql_executor_security.py::TestExecutorRobustness::test_concurrent_execute_serializes_on_one_connection` | 4 个线程全部收到 `Database file not found` | 同上 | 同上 |

### 2.3 21 个 error 逐项归类

21 个 error 全部是 `create_app()` / `DigitalEmployee` 构造失败，异常均为：

```text
ValueError: 'intent' is already being used as a state key
```

分布：

| 测试文件 | error 数 | 说明 |
|---|---:|---|
| `tests/unit/test_phase6_api_routes.py` | 9 | `client` fixture 调用 `create_app()` |
| `tests/unit/test_phase6_sse.py` | 4 | 同上 |
| `tests/unit/test_phase6_stream_evidence.py` | 8 | 直接构造 `DigitalEmployee` |
| 合计 | **21** | 同一根因，不是 21 个独立业务缺陷 |

### 2.4 其他 Critical / High 问题

1. **LangGraph 版本漂移风险**：原 `requirements.txt` 只有 `langgraph>=0.2`，
   `langchain` 与 `langchain-core` 未绑定，实际环境出现
   `langchain 1.3.4 + langchain-core 0.3.86` 的不兼容组合。
2. **`pip install .` 不安装运行时依赖**：`pyproject.toml` 的 `dependencies = []`。
3. **打包只包含 `src/__init__.py`**：`packages = ["src"]` 导致 wheel 里没有
   `src/api`、`src/core` 等子包。
4. **`POST /api/chat` 数据暴露**：SSE 路由做了 evidence 脱敏，一次性接口直接
   `ev.model_dump()`，会返回 SQL rows / chunk 原文。
5. **Benchmark 数量不一致**：文件实际 480 条唯一记录，文档写 487。
6. **KG 评估集重复 ID**：`kg_eval.jsonl` 63 行但只有 58 个唯一 ID。
7. **运行数据/产物缺失**：`data/runtime/wwi.duckdb`、`artifacts/phase5` 均不存在，
   导致 SQL 测试、benchmark 收集、Evaluation Center 失败。
8. **仓库没有 Git**：已先备份再初始化，避免覆盖用户工作。

---

## 3. 修复内容与变更文件

### 3.1 LangGraph 状态键冲突（提交 `b72f637`）

- 文件：`src/graph/builder.py`、`src/api/routes/chat_stream.py`
- 做法：内部节点重命名为
  `intent_understanding`、`supervisor_route`、`sql_execution`、
  `rag_retrieval`、`answer_generation`；
  `AgentState` 字段、图拓扑、API 响应、SSE 语义不变。
- SSE 兼容：`chat_stream.py` 将内部节点名映射回旧 step 名
  `intent` / `route` / `sql` / `rag` / `answer`，事件类型
  （`task_started`、`step`、`routing`、`tool_started`、`tool_completed`、
  `verification`、`answer`、`guard`、`completed`、`error`）保持不变。
- 没有通过降级 LangGraph 来掩盖问题。

### 3.2 数据暴露收敛（提交 `6c93e6c`）

- 新增 `src/api/redaction.py`：统一 evidence 白名单/投影。
- 修改 `src/api/routes/chat.py`：`POST /api/chat` 使用同一脱敏逻辑。
- 修改 `src/api/routes/chat_stream.py`：复用共享模块，避免两份规则漂移。
- 新增 `tests/unit/test_chat_data_exposure.py`（3 个测试）：
  验证一次性响应不含 raw rows、chunk 原文，且 SSE 仍保留 evidence 引用。
- 兼容性：保留响应字段与状态值；仅将 `evidence` 内容收敛为用户安全投影，
  与 SSE 既有规则一致。

### 3.3 Benchmark 与 KG 数据校准（提交 `9204d3e`）

- `data/eval/enterprise_tasks.jsonl`：保持 **480 行 / 480 唯一 ID**，
  不新增、不删除样本；487 是规划目标，文档统一改为 480。
- `data/eval/kg_eval.jsonl`：原 63 行 / 58 唯一 ID；重复来自追加问题造成的
  ID 碰撞，不是重复内容。第 59–63 行 `kg-rq-006..010` 重编号为
  `kg-rq-059..063`，内容不变；现为 **63 行 / 63 唯一 ID**。
- 去重规则：ID 必须唯一；完全相同记录保留首次出现；ID 相同但内容不同的记录
  保留，后者顺序重编号。
- 原始快照：`data/eval/archive/phase0_20261130/`。
- 版本记录：`data/eval/DATASET_VERSIONS.md`（规则、哈希、修改前后计数）。
- 当前 SHA256：
  - `enterprise_tasks.jsonl`：`9b41ff7cb46329ea1d0b61fbbb7c58cd01f806a31bc04a35723c0e018e9d3ca5`
  - `kg_eval.jsonl`：`e583afc6a8de9109d7e0b121a3dbc80a398bfa5497d14e012f06c193b61896c2`
- 同步修正文档/脚本/测试注释中的 487：`README.md`、`ADR.md`、
  `FAILURE_HANDBOOK.md`、`data/README.md`、`data/eval/*.md`、
  `docs/ARCHITECTURE.md`、`docs/DATASET.md`、`docs/EVALUATION.md`、
  `docs/RESEARCH.md`、`docs/ROADMAP.md`、`docs/phase2.3`、`docs/phase3`、
  `docs/phase5`、`scripts/build_enterprise_tasks.py`、
  `scripts/run_enterprise_ablation.py`、`tests/unit/test_intent_ambiguity.py`。

### 3.4 依赖与打包（提交 `7d69948`）

- `pyproject.toml`：
  - `dependencies` 从空列表改为固定版本的运行依赖；
  - 包发现从 `packages = ["src"]` 改为
    `[tool.setuptools.packages.find] include = ["src*"]`，
    并排除 `src.frontend*`。
- `requirements.txt`：固定经过验证的版本，关键组合：
  - `langgraph==0.3.34`
  - `langchain-core==0.3.86`
  - `langchain==0.3.27`
  - `langchain-text-splitters==0.3.11`
  - `fastapi==0.141.1`、`pydantic==2.13.4`、`duckdb==1.5.5` 等
- 兼容性约束：`langgraph 0.3.34` 要求 `langchain-core >=0.1,<0.4`；
  `langchain 1.x` 要求 `langchain-core >=1.4`，会破坏 LangGraph 0.3.x，
  因此不升级 LangChain 1.x，也不降级 LangGraph。
- 新增 `requirements.lock`：记录解析后的运行时闭包。
- `requirements-dev.txt`：固定 pytest / pytest-asyncio / coverage / ruff / mypy。
- 验证：`python -m pip wheel --no-deps .` 生成的 wheel 包含 **72 个 .py 模块**，
  包括 `src/api/*`、`src/core/*`；wheel METADATA 中 `Requires-Dist` 正确列出
  全部运行时依赖。
- 说明：全局 `pip check` 仍报告 `langchain-classic`、`langchain-community`、
  `langchain-openai`、gradio、llamafactory 等与本项目运行时无关的环境冲突；
  项目自身依赖组合已单独验证可导入、可运行。

### 3.5 运行数据与评估产物恢复（提交 `49d9cb4`）

- 通过真实脚本 `scripts/import_wwi.py` 获取并导入 WideWorldImporters SSDT：
  - 105 个 DDL/种子脚本，4 个 DDL 脚本，58 个种子脚本；
  - 48 张表，初始 39,122 行；244 条游标驱动种子按设计跳过（T-SQL 游标无法
    直接在 DuckDB 执行）。
- 下载 AdventureWorks OLTP 官方安装脚本（17,486,641 字节），解压 69 个 CSV，
  通过 `scripts/import_adventureworks.py` 映射到 WWI 命名的业务表：
  - `Sales_Orders` 31,465
  - `Sales_OrderLines` 121,317
  - `Sales_Customers` 19,820
  - `Sales_InvoiceLines` 121,317
  - `Sales_Invoices` 31,465
  - `Warehouse_StockItems` 504
  - `Purchasing_Suppliers` 104
  - 最终 48 张表合计 417,330 行。
- 重新生成 `data/schemas/database_schema.yaml`、`data_dictionary.yaml`、
  `sql_fewshots.yaml`（7 条经真实查询验证的 few-shot）。
- 运行 `python scripts/run_enterprise_ablation.py --offline`：
  - 10 个系统 × 480 任务全部完成；
  - `artifacts/phase5/baseline_ablation_summary.json` 已生成并入库；
  - B2_static_rag / B3_static_sql 因 offline 无 live BGE-M3/Milvus，
    按脚本记录原因跳过，未伪造结果。
- `data/README.md` 补充数据库与 artifacts 的重建步骤。
- `docs/phase5/EXPERIMENT_REPORT.md`、`docs/EVALUATION.md` 增加“Phase 0 重跑”
  说明，保留历史表格但明确区分，避免把旧数据当当前结果。

### 3.6 Phase 0 重跑指标（offline-deterministic，真实脚本产物）

| System | Tasks | Success | Tool F1 | Route Acc | p95 ms |
|---|---:|---:|---:|---:|---:|
| A_full | 480 | 0.331 | 0.392 | 0.381 | 226.3 |
| B_no_verification | 480 | 0.331 | 0.392 | 0.381 | 213.2 |
| C_static_no_verification | 480 | 0.008 | 0.010 | 0.329 | 215.9 |
| B4_rule_routing | 480 | 0.435 | 0.458 | 0.421 | 196.8 |
| abl_w_dynamic_routing | 480 | 0.008 | 0.010 | 0.329 | 234.2 |
| abl_w_kg | 480 | 0.331 | 0.392 | 0.381 | 232.3 |
| abl_w_hybrid_retrieval | 480 | 0.331 | 0.392 | 0.381 | 227.0 |
| abl_w_reranker | 480 | 0.331 | 0.392 | 0.381 | 227.9 |
| abl_w_verification | 480 | 0.331 | 0.392 | 0.381 | 215.9 |
| B1_llm_only | 480 | 0.000 | 0.010 | 0.094 | 0.0 |

这些数字来自 `artifacts/phase5/baseline_ablation_summary.json`，未手工填写。
历史 Phase 5 表格对应旧的合成种子数据，两者不可逐项对比。

---

## 4. 测试结果

### 4.1 最终全量测试

命令：

```bash
EMBEDDING_FORCE_OFFLINE=1 LLM_FORCE_OFFLINE=1 HF_HUB_OFFLINE=1 \
python -m pytest tests -q
```

结果：**547 passed, 19 skipped, 0 failed, 0 errors**（76.18s）。

| 范围 | 通过 | 失败 | 跳过 | 说明 |
|---|---:|---:|---:|---|
| 单元测试 `tests/unit` | 526 | 0 | 0 | 含新增的 3 个数据暴露测试 |
| 集成测试 `tests/integration` | 21 | 0 | 19 | 19 个跳过均有明确环境原因 |
| 合计 | **547** | **0** | **19** | |

### 4.2 此前被阻塞的测试

| 测试 | 修复前 | 修复后 |
|---|---|---|
| `tests/unit/test_sql_executor_security.py` | 3 failed + 缺失数据 | 38/38 passed |
| `tests/unit/test_enterprise_benchmark.py` | 收集期 `ValueError: not enough values to unpack` | 通过（集合与用例均已运行） |
| `tests/unit/test_phase6_api_routes.py::test_evaluation_summary_available_flag` | `available is False` | passed（真实 artifact 已生成） |
| `tests/unit/test_phase6_stream_evidence.py` | 8 errors / 3 failed | 全部通过 |

### 4.3 未运行 / 不计为通过

| 项目 | 状态 | 原因 |
|---|---|---|
| 前端构建与前端测试 | **未运行** | 本机没有 Node/npm，无法执行 `npm install/build/test` |
| Docker Compose 启动验证 | **未运行** | 本机没有可用的 Docker 验证环境 |
| live Milvus RAG 集成测试 | **跳过** | Milvus `localhost:19530` 不可达 |
| live Neo4j KG 测试 | **跳过** | 未设置 `NEO4J_INTEGRATION=1` / 无 Neo4j 实例 |
| live LLM 路由测试 | **跳过** | 未配置 LLM endpoint |
| B2_static_rag / B3_static_sql 评测 | **跳过（记录原因）** | offline 无 live BGE-M3/Milvus；脚本明确写入 `skipped_with_reason` |
| 性能/压力/长稳测试 | **未运行** | Phase 0 未包含该类验收 |

这 19 个 skip 不会被计入“通过”；它们的环境原因保留在 pytest 输出中。

---

## 5. API 契约与启动状态

### 5.1 API 清单

OpenAPI 实测：**16 个路径 / 17 个操作（含 `/health`）**；
其中 15 个 `/api/*` 路径、16 个 `/api/*` 操作。全部既有路由存在：

- `/api/chat`、`/api/chat/stream`
- `/api/evaluation/summary`
- `/api/analytics/summary`、`/api/analytics/trends`
- `/api/graph/entities`、`/api/graph/relations`
- `/api/knowledge/documents`、`/{doc_id}`、`/{doc_id}/content`
- `/api/reports`、`/{report_id}`、`/{report_id}/download`
- `/api/tasks`（GET/POST）、`/api/tasks/{task_id}`
- `/health`

没有新增、删除或改名 API；响应字段与状态值保持兼容。

### 5.2 启动 / 冒烟结果（TestClient，实际执行）

| 检查 | 结果 |
|---|---|
| `create_app()` | 成功 |
| `GET /health` | 200；`status=ok`，`database=ok`，`embedding=ok (fake)`，`llm=offline`，`milvus=offline` |
| `GET /api/evaluation/summary` | 200；`available=true`；`baselines=5`，`ablations=5` |
| `POST /api/chat` | 200；返回完整契约字段；无 raw rows；evidence 已脱敏 |
| `POST /api/chat/stream` | 200；11 个 SSE 事件；step 含 `intent`、`route`、`execute`、`answer` 等旧名称；最后为 `completed` |

说明：`milvus=offline`、`llm=offline` 是当前机器的真实状态；服务以降级模式启动，
没有把 offline 状态伪装成在线。

---

## 6. 剩余问题与未恢复项

1. **live 服务未接入**：Milvus、Neo4j、LLM 均未在当前环境启动；相关 19 个集成
   测试只能跳过。需要在有服务的环境补跑后才能声称 live 链路通过。
2. **前端未验证**：Node/npm 不可用，Vue 构建、页面回归、浏览器端 SSE 渲染均未运行。
3. **Docker 未验证**：无法确认 Compose 编排在当前机器可启动。
4. **B2/B3 baseline 未运行**：offline 模式依赖 live BGE-M3/Milvus，脚本按设计跳过，
   不应在对外材料中写成“已完成”。
5. **Phase 5 历史指标未逐项复验**：旧报告表格对应旧的合成种子数据；Phase 0 已用
   当前数据库重跑并生成新 artifact，但两套数字不可直接对比。新结果已单独标注。
6. **部分表仍为 0 行**：23 张表为空，其中大部分是 `*_Archive`；非归档空表包括
   `Application_SystemParameters`、`DataLoadSimulation_FicticiousNamePool`、
   `Purchasing_PurchaseOrders`、`Purchasing_PurchaseOrderLines`、
   `Purchasing_SupplierTransactions`、`Warehouse_StockItemTransactions`。
   这些表没有对应的 AdventureWorks CSV 映射，或依赖游标驱动种子（244 条已跳过），
   未用伪造数据填充。
7. **全局 pip 环境冲突**：`pip check` 报告的
   `langchain-classic`、`langchain-community`、`langchain-openai`、gradio、
   llamafactory 冲突来自本机其他项目；本项目运行时依赖已按锁文件单独验证。
8. **SSE 连接断开/重连、并发会话隔离**：Phase 0 未做专项压测，未声称通过。
9. **安全测试覆盖**：已修复 SQL guard / 数据暴露的已知问题，但未做完整渗透测试。

---

## 7. Git 变更日志

```text
49d9cb4 data(runtime): restore WWI+AdventureWorks data and regenerate eval artifacts
7d69948 build(deps): install runtime dependencies and package all src modules
9204d3e data(eval): calibrate benchmark counts and de-duplicate kg eval ids
6c93e6c fix(api): apply shared evidence redaction to POST /api/chat and SSE
b72f637 fix(graph): avoid LangGraph state-key collision; preserve legacy SSE step names
9986934 chore: baseline before Phase 0 stability fixes
```

工作区最终状态：干净（`git status` 无未提交改动）。

---

## 8. Phase 0 验收对照

| 验收项 | 结果 |
|---|---|
| `pytest` 全绿 | ✅ 547 passed / 0 failed / 0 errors；19 个跳过已注明原因 |
| `create_app()` 成功 | ✅ |
| 现有 API 契约（17 个操作）通过 | ✅ 路由清单完整，相关测试通过 |
| 文档数据集数量与实际一致 | ✅ 480；KG 63 行 / 63 唯一 ID |
| LangGraph 不再报 state key 冲突 | ✅ 4 种图组合均可构建 |
| `POST /api/chat` 数据脱敏 | ✅ 与 SSE 共用白名单，3 个专项测试通过 |
| `pip install .` 安装运行时依赖 | ✅ wheel 含 72 个模块与完整 Requires-Dist |
| 运行时数据库与 Phase 5 摘要可恢复 | ✅ 真实脚本重建并生成 artifact |
| 未实现 2.0 功能 | ✅ |
| 未执行项不冒充通过 | ✅ 前端/Docker/live 服务/B2/B3 均明确列为未运行或跳过 |

Phase 0 到此收口；未进入 Phase 1。
