# 系统架构设计（ARCHITECTURE）

> 状态：Phase 2.3 已更新（2026-09-30）。
> 本文档描述系统架构与约束。Phase 2.1 已实现 RAG 真实链路（BGE-M3 + Milvus），
> Phase 2.2 已实现 Hybrid 检索（Dense + BM25 + RRF），
> **Phase 2.3 已实现 BGE-Reranker-v2-M3 重排阶段**（默认 `reranker.enabled=false`，
> 正式实验时开启；candidate-first / rerank-second，Reranker 不参与原始召回），
> **Phase 2.4 已实现 Neo4j 知识图谱链路**（图谱构建 + KG Tool + 安全 Cypher，§13），
> **Phase 3 已实现 Task-Adaptive Routing 动态路由 + 多工具执行融合**
> （`src/nodes/task_router.py` + `src/nodes/multi_tool_execution.py`，§10/§13）。
> Claim-Evidence Verification 已于 Phase 4 实现（`src/core/claim_verifier.py` +
> `src/nodes/claim_extraction.py` / `evidence_collection.py` / `verification.py` / `answer_guard.py`），见 §16。
> **Phase 5 已完成端到端评测框架**：`src/evaluation/enterprise_metrics.py`
> （分层指标）+ `src/evaluation/enterprise_systems.py`（系统/消融矩阵）+
> `scripts/run_enterprise_eval.py`（端到端 runner）+
> `scripts/analyze_enterprise_failures.py`（分组 + 失败分析）；
> 数据由 `data/eval/enterprise_tasks.jsonl`（480 条统一 Benchmark）驱动，
> 结果写入 `artifacts/phase5/`（gitignored）。

---

## 1. 分层架构总览

系统分为五层，层间只能自上而下调用，禁止跨层反向依赖。

```
┌─────────────────────────────────────────────────────────────┐
│ L1 用户交互层                                                 │
│    Vue3 + TypeScript + Element Plus + ECharts                │
│    对话 / 任务提交 / 执行过程 / 证据与图表 / 报告              │
└──────────────────────────┬──────────────────────────────────┘
                           │ HTTP + SSE（流式）
┌──────────────────────────▼──────────────────────────────────┐
│ L2 AI 数字员工核心层                                          │
│    LangGraph StateGraph + AgentState                         │
│    Intent → Router → 执行 → 融合 → 验证 → 输出                │
└──────────────────────────┬──────────────────────────────────┘
                           │ Tool Calling（白名单 + 权限治理）
┌──────────────────────────▼──────────────────────────────────┐
│ L3 Tool Layer                                                │
│    rag / sql / kg / analysis / chart / report                │
└──────────────────────────┬──────────────────────────────────┘
                           │ 各存储的专用客户端
┌──────────────────────────▼──────────────────────────────────┐
│ L4 企业知识与数据层                                           │
│    Milvus（向量检索） DuckDB（业务数据） Neo4j（关系）          │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│ L5 Infrastructure Layer                                      │
│    LLM(Qwen) / Embedding(BGE-M3) / Reranker / 配置 / 日志      │
│    Trace / 异常 / 工具注册 / 评估                              │
└─────────────────────────────────────────────────────────────┘
```

---

## 2. 用户交互层（L1）

- 技术：Vue3 + TypeScript + Vite + Element Plus + Pinia + ECharts。
- 通过 FastAPI 的 HTTP 接口提交任务，通过 **SSE** 接收流式执行过程。
- 必须展示的不只是最终答案，还包括：命中的工具、检索到的证据、SQL 语句、
  图谱路径、验证结论（哪条 claim 被支持 / 不被支持）。
- **可见性要求**：证据与验证结果是一等公民，因为系统的核心主张是"结论可追溯"。
- 目录：`src/frontend/Vue3/`（Phase 6 已实现：8 个页面 + SSE Trace + 证据/校验面板 +
  结果导出与报告下载）。

## 3. AI 数字员工核心层（L2）

以 **LangGraph StateGraph** 编排，所有节点读写同一个 `AgentState`。

节点清单（`src/nodes/`）：

| 节点 | 职责 |
|---|---|
| `intent_understanding` | 解析意图、槽位、约束、置信度 |
| `supervisor_router` | **任务自适应路由**：选择工具集合与执行顺序 |
| `rag_retrieval` | 混合检索企业知识 |
| `sql_execution` | Text-to-SQL 生成、安全校验、执行 |
| `tool_invocation` | 统一工具选择与调用入口 |
| `clarification` | 任务信息不足时生成澄清问题 |
| `answer_generation` | 多源证据融合与答案生成 |
| `verification` | **Claim-Evidence Verification** |
| `feedback_learning` | 反馈收集与失败样例沉淀 |

工作流构建与状态持久化位于 `src/graph/builder.py` 与 `src/graph/checkpointer.py`。

## 4. Tool Layer（L3）

Agent 的"手"。**Agent 只能通过 Tool Registry 中登记的工具执行实际操作**（白名单，非黑名单）。

| 工具 | 职责 | 后端 |
|---|---|---|
| `rag_tool` | 企业知识检索 | Milvus |
| `sql_tool` | 只读业务数据查询 | DuckDB |
| `kg_tool` | 关系与路径查询（预定义 Cypher 模板） | Neo4j |
| `analysis_tool` | 受控 Pandas / NumPy 分析 | 内存 |
| `chart_tool` | 生成 ECharts 所需数据结构 | 内部 |
| `report_tool` | 组装结构化报告 | 内部 |

治理规则（`config/tool_registry.yaml`）：
- `whitelist_only: true`，未登记的工具有调用即失败；
- 每个工具声明 `timeout` 与 `permissions`（是否只读、是否可写、是否可联网）；
- 所有调用必须记录输入、耗时与结果，供评估与失败分析使用；
- **不允许执行任意用户 Python 代码**；
- **不允许 LLM 直接生成任意 Cypher**。

## 5. 企业知识与数据层（L4）

| 存储 | 唯一职责 | 明确不负责 |
|---|---|---|
| **Milvus** | 非结构化知识的向量召回（Hybrid 的 Dense 侧） | 业务数据聚合、关系查询 |
| **BM25（进程内）** | 非结构化知识的关键词召回（Hybrid 的 Sparse 侧） | 语义召回、业务数据 |
| **DuckDB** | 业务数据、Text-to-SQL、统计分析（**只读**） | 向量检索、图遍历 |
| **Neo4j** | 实体关系、路径、组织与业务关系（Phase 2.4） | 业务数据的聚合计算 |

**职责不得混用。** 例如"某部门报销总额"必须走 DuckDB，
"某部门下有哪些岗位、汇报关系如何"走 Neo4j，
"报销制度规定上限是多少"走 Milvus + BM25（Hybrid，RRF 融合）——三者不能相互替代。
BM25 与 Milvus 共用同一批 chunk（`chunk_id` 对齐），BM25 只是对 Milvus
向量召回的**关键词补全通道**，不替代向量侧。

## 6. Infrastructure Layer（L5）

| 组件 | 文件 | 约束 |
|---|---|---|
| LLM 客户端 | `src/core/llm_client.py` | 唯一调用入口；业务代码不得直接耦合模型 SDK |
| Embedding | `src/core/embedder.py` | 统一封装 BGE-M3（真实模型） |
| 向量库接口 | `src/core/vector_store.py` | 统一封装 Milvus（Dense 召回） |
| 关键词召回 | `src/core/bm25_store.py` | 统一封装 BM25（Sparse 召回，与 Milvus chunk 对齐） |
| 混合检索 | `src/core/hybrid_retriever.py`, `src/core/retrieval_types.py` | Dense + BM25 + RRF（k=60）统一接口 |
| Reranker | `src/core/reranker.py` | BGE-Reranker-v2-M3 重排（Phase 2.3 已实现，默认关闭） |
| SQL 执行器 | `src/core/sql_executor.py` | 只读、语句白名单、行数上限、超时 |
| 配置加载 | `src/core/config_loader.py` | 读取 `config/*.yaml`；密钥来自环境变量 |
| 工具注册 | `src/core/tool_registry.py` | 白名单与权限校验 |
| 可观测性 | `src/core/observability.py` | 结构化日志、Trace、耗时 |
| 异常体系 | `src/core/exceptions.py` | 统一异常类型，便于失败归因 |

---

## 7. AgentState

`AgentState` 是贯穿全流程的唯一任务状态（定义于 `src/core/state.py`，Phase 1 实现）。
所有节点读取并更新它，禁止在节点之间传递隐式状态。

计划的字段分组：

| 分组 | 字段（计划） | 说明 |
|---|---|---|
| 任务 | `task_id`, `user_task`, `conversation` | 输入与上下文 |
| 理解 | `intent`, `slots`, `constraints`, `intent_confidence` | 意图理解结果 |
| 路由 | `selected_tools`, `routing_plan`, `routing_confidence`, `routing_history` | 路由决策与轨迹 |
| 执行 | `tool_calls`, `tool_results`, `errors` | 工具调用记录 |
| 证据 | `evidence` | 统一证据列表（见下） |
| 分析 | `analysis_results` | 受控分析输出 |
| 答案 | `answer`, `citations`, `chart_spec`, `report` | 生成结果 |
| 验证 | `claims`, `claim_verdicts`, `support_score`, `verification_status` | 验证结果 |
| 控制 | `iteration`, `status`, `next_action`, `latency_ms` | 流程控制与终止条件 |

**统一证据模型（计划）**：

```python
Evidence = {
    "evidence_id": str,      # 稳定 ID，跨重跑可复现
    "source_type": str,      # "milvus" | "duckdb" | "neo4j" | "analysis"
    "source_ref": str,       # chunk id / sql 结果集 / 图谱路径 / 分析函数
    "content": str,          # 供 LLM 阅读的证据文本
    "payload": dict,         # 结构化原始数据
    "score": float,          # 检索或计算得到的相关度
    "metadata": dict,        # 文档元数据 / 表名 / 时间范围等
}
```

统一证据模型是**多源融合（创新点 2）的前提**：只有把四种来源放进同一个结构，
才能做去重、加权、引用与验证。

## 8. Intent Understanding

- 输入：用户任务、对话上下文、意图分类体系（`config/routing_rules.yaml` 的 `intent` 段）。
- 输出：`intent`、`slots`、`constraints`（时间范围 / 部门 / 阈值）、`confidence`。
- 意图体系：`information_query`、`knowledge_qa`、`text_to_sql`、`data_analysis`、
  `relation_query`、`multi_source_reasoning`、`complex_agent_task`、`chitchat_or_out_of_scope`。
- **不猜测**：置信度低于阈值或属于超范围请求时，转交 `clarification` 节点或明确拒答。

## 9. Supervisor Router

- 输入：`intent`、`slots`、路由规则、工具注册表、当前已有证据。
- 输出：`selected_tools`、`routing_plan`、`confidence`。
- 支持多工具组合，默认最小工具集原则（能一个工具解决就不调用第二个）。
- 记录 `routing_history`，使路由决策可以被评估（Routing Accuracy）与消融。

## 10. Task-Adaptive Routing（创新点 1）

路由不是"关键词匹配到工具"，而是依据**任务类型 + 数据结构 + 证据需求**选择执行路径。

策略声明于 `config/routing_rules.yaml`：

| intent | 优先工具链 |
|---|---|
| information_query | sql |
| knowledge_qa | rag |
| text_to_sql | sql → analysis |
| data_analysis | sql → analysis → chart |
| relation_query | kg → sql |
| multi_source_reasoning | rag + sql + kg + analysis |
| complex_agent_task | rag + sql + kg + analysis + chart + report |

关键策略点：
- 数值型问题优先结构化数据，定义型问题优先文档，关系型问题优先图谱；
- 工具失败或结果为空时按 `fallback` 策略接管，而不是直接失败；
- 证据不足时**升级**为多工具路径（`on_low_evidence: escalate_to_multi_tool`）；
- 对 `text_to_sql / data_analysis / multi_source_reasoning / complex_agent_task`
  强制要求进入验证节点。

与固定流水线的差异，正是消融实验 A 要量化的问题。

## 11. RAG

**Phase 2.1 实现的 dense 检索链路（真实 BGE-M3 + 真实 Milvus）**：

```
Query → BGE-M3 (1024-dim, L2-normalised) → Milvus Top-K → RetrievalResult (source preserved)
```

- Collection（名称 / metric / index 均来自 `config/settings.yaml`）：
  `chunk_id / document_id / title / source / category / text / metadata_json / vector`。
- 每个 chunk 保留 `source`（文档路径）与 `title`（文档标题），下游答案可引用。
- 正式后端为 Milvus；fake 后端（进程内 hash 向量）仅限单元测试 / 测试模式，
  且必须显式选择（`create_vector_store(backend="fake")`），Milvus 失败时**禁止**静默降级。
- 输出进入统一证据模型（`source_type = "milvus"`，`source_ref = milvus:chunk_id`）。

**Phase 2.2 已实现的 Hybrid 检索链路（Dense + BM25 + RRF）**：

```
                ┌─→ BGE-M3 Dense Retrieval ─→ Milvus ─→ Dense Results ─┐
Query ───────────┤                                                       ├─→ RRF Fusion ─→ Top-K ─→ Answer
                └─→ BM25 Retrieval (keyword) ─────→ BM25 Results ───────┘
```

通道分工：

- **Milvus（Dense）**：负责语义向量召回——由 BGE-M3 把 query 与 chunk 编码为
  1024 维向量后做相似度检索，擅长同义/近义等语义相近表述；
- **BM25（Sparse）**：负责关键词召回——在**同一批 chunk 语料**（`chunk_id` 与
  Milvus 对齐）上统计关键词出现做稀疏检索，擅长专有名词、编号、精确术语；
- **RRF（Reciprocal Rank Fusion, k=60）**：基于**排名**（rank）对两条通道
  的结果融合：`RRF(d) = Σ_c 1/(k + rank_c(d))`。**不直接相加 Dense / BM25 的
  原始 score**（两者量纲不可比），缺失通道的 chunk 该项记 0。

**Phase 2.3 已实现的 Reranker 重排链路（BGE-Reranker-v2-M3）**：

```
Query ─→ Dense + BM25 ─→ RRF ─→ Candidate Top-N (candidate_k=20)
                                 │
                                 ▼
                        BGE-Reranker-v2-M3（仅对候选重排）
                                 │
                                 ▼
                        Final Top-K (final_k=5)
```

- **Reranker 是重排阶段（reranking stage），不是召回阶段（retrieval
  stage）**：它只接收 RRF 融合后的候选列表并重新排序，**绝不参与**
  Dense / BM25 的原始召回，也绝不扫描整个知识库；
- 输入：query + 候选 chunk（`candidate_k` 条）；输出：按 cross-encoder
  相关性分重排后的 `final_k` 条，携带 `rerank_score / rerank_rank`，
  并原样保留 `dense_score / dense_rank / bm25_score / bm25_rank /
  fusion_score / source / title / text / metadata`；
- 默认配置 `reranker.enabled=false`（legacy dense / bm25 / hybrid 行为不变）；
  正式实验时置 `true`。模型加载失败时**抛出** `RerankerUnavailableError`，
  **禁止**静默降级到 fake / 随机打分（fake backend 仅限单元测试）。

实现位置：`src/core/bm25_store.py`（BM25）、`src/core/retrieval_types.py`
（RRF 与统一结果类型）、`src/core/hybrid_retriever.py`（统一接口
`search_dense / search_bm25 / hybrid_search / hybrid_rerank_search`，
`retrieval_mode` 支持 `dense | bm25 | hybrid | hybrid_rerank`）、
`src/core/reranker.py`（Reranker 封装与 batch scoring）。
上层（`rag_tool` / `rag_retrieval` 节点 / 答案生成）只调用该统一接口，
**不直接操作 Milvus、BM25 或 Reranker 内部实现**。

统一结果携带：`chunk_id / dense_score / dense_rank / bm25_score / bm25_rank /
fusion_score / rerank_score / rerank_rank`（后两者仅 `hybrid_rerank`
模式填充），并保留 `source / title / text / metadata`。

**当前未实现（Phase 4 已交付）**：

- ✅ Claim-Evidence Verification（`src/core/claim_verifier.py` 分层引擎 +
  `src/nodes/claim_extraction.py` / `evidence_collection.py` / `verification.py` /
  `answer_guard.py`，经 `build_graph(phase4=True)` 接入尾链，详见 §16）。

> Phase 2.4 的 Knowledge Graph / 图谱构建 / KG Tool 已在 §13 实现；
> Phase 3 的 Task-Adaptive Routing 动态路由 + 多工具执行融合已在
> `src/nodes/task_router.py` + `src/nodes/multi_tool_execution.py`
> 实现（`build_graph(phase3=True)`），均不再属于"未实现"清单。

## 12. SQL

链路：`问题 + Schema + 数据字典 + Few-shot → LLM 生成 SQL → 安全校验 → 只读执行 → 结果集`

- **安全校验**（`src/core/sql_executor.py`）：仅允许 `SELECT` / `WITH`，
  禁用 `INSERT/UPDATE/DELETE/DROP/CREATE/ALTER/ATTACH/COPY/PRAGMA` 等，
  强制行数上限与超时。
- **数据字典约束**：`data/schemas/data_dictionary.yaml` 定义指标口径（如"活跃客户"），
  使 SQL 生成与后续验证共用同一定义，避免"口径漂移"。
- 歧义登记表（`ambiguity_register`）声明哪些问法必须先澄清（如"大客户"）。
- 输出进入统一证据模型（`source_type = "duckdb"`）。

## 13. Knowledge Graph

- Neo4j + Cypher，**仅使用预定义模板**（`kg_tool` 的 `template_id` + 参数），
  由 `config/tool_registry.yaml` 中 `llm_generated_cypher: false` 强制约束。
- 原因：LLM 生成任意 Cypher 在生产环境中不可控（性能、越权、错误语义），
  且模板化后查询语义可被评估与复现。
- 适用范围：组织与汇报关系、客户-订单-产品关系、部门-岗位关系、实体路径。
- 输出进入统一证据模型（`source_type = "neo4j"`，`source_ref` 记录模板 ID 与路径）。

**Phase 2.4 已实现的图谱链路**：

```
DuckDB (wwi.duckdb)  ──scripts/build_kg.py──▶  Neo4j（4,723 节点 / 3,880 关系）
                                                   │
                                                   ▼
                              src/core/cypher_validator.py（read-only 白名单）
                                                   │
                                                   ▼
                              src/tools/kg_tool.py（预定义模板，参数化 Cypher）
```

- **`src/core/neo4j_client.py`**：唯一持有 Neo4j driver 的模块；
  凭证来自环境变量（`NEO4J_PASSWORD` 等），异常映射为
  credential-safe 的 `Neo4jError` 子类；read-only 路径
  （`execute_readonly`）在进网络前做语句白名单校验（MATCH / RETURN /
  WITH 开头，禁写关键字）。
- **`src/core/neo4j_schema.py`** + `config/neo4j_schema.yaml`：幂等
  约束/索引 DDL（Neo4j 5 `FOR ... REQUIRE` 语法），可重复执行。
- **`scripts/build_kg.py`** + `data/schemas/kg_mapping.yaml`：DuckDB →
  实体/关系抽取 → Neo4j MERGE；幂等、`--reset` 只清 `__graph='eae'`
  命名空间（不删库中其他数据）；所有节点/关系带 `__source` 溯源。
- **`src/core/cypher_validator.py`**：纯函数读-only 校验器，KGTool 的
  每个模板在导入期即通过校验；构造型语句（`relationship_exists`）
  在执行前二次校验。
- **`src/tools/kg_tool.py`**：20+ 预定义业务模板（实体查找 / 一跳 /
  两跳 / 多跳 / 聚合 / 跨实体 / 关系存在性），统一结果封装
  `{success, data, rows, source, query_type, latency_ms}`；失败路径
  不泄露密码/连接串/堆栈。
- **数据事实**：`Sales_OrderLines` 在 WWI 样例中为空，Order→StockItem
  经 `Sales_Invoices` + `Sales_InvoiceLines` 派生（HAS_LINE 边，
  `__source` 标记 `derived`）；null FK 不建边。


## 14. Tool Calling

- 所有工具调用经 `src/core/tool_registry.py` 统一入口，执行前校验白名单、权限与超时。
- 调用记录写入 `AgentState.tool_calls`：工具名、参数、耗时、状态、错误。
- 失败处理：单工具失败不终止任务，按 `routing_rules.yaml` 的 `on_tool_error: record_and_continue`
  记录并尝试替代路径；全部失败才进入降级答复。
- 并发上限 `max_parallel_calls: 4`，避免本地模型与数据库过载。

## 15. Result Aggregation

- 将 `AgentState.evidence` 中的多源证据归一化为统一证据列表：
  去重（同一 chunk / 同一结果集）、按来源与相关度加权、按时间与部门过滤冲突项。
- 冲突处理原则：结构化数据 > 文档描述（当文档可能过期时），
  但冲突本身必须被记录并在答案中显式说明，不允许静默取舍。
- 融合结果同时供答案生成与验证节点使用。

## 16. Claim-Evidence Verification（创新点 3）

流程：

```
Answer
  → Claim Extraction        拆分为原子事实性结论
  → Evidence Matching       为每条 claim 匹配候选证据
  → Support Check           判定 supported / partially_supported / unsupported / contradicted
  → Pass / Retry / Correct  通过则输出；不通过则重试或修正，超过上限则降级并标注
```

- 输出 `claims`、`claim_verdicts`、`support_score`、`verification_status`
  并进入最终答案的引用信息，前端可展开查看。
- 阈值与失败动作由 `config/settings.yaml` 的 `verification` 段控制
  （`min_support_score`、`max_retry`、`on_failure`）。
- 评估指标 **Evidence Support Rate** 即由此模块产出，消融实验 C 验证其必要性。

## 17. Final Output

三种输出形态：

1. **Answer**：带内联引用的自然语言结论，引用指向 `evidence_id`。
2. **Chart**：`chart_tool` 生成的 ECharts 数据结构，由前端渲染。
3. **Report**：`report_tool` 组装的结构化报告（结论、数据、证据、图表、方法说明）。

未通过验证的结论必须以显式标注的形式输出（例如"缺少证据支持"），
**不允许把未验证结论伪装成已验证结论**。

## 18. 端到端主线

```
用户任务
  ↓
Intent Understanding
  ↓
Supervisor Router（Task-Adaptive Routing）
  ↓
┌──────────────┬──────────────┬──────────────┐
│  RAG Tool    │  SQL Tool    │  KG Tool     │
└──────────────┴──────────────┴──────────────┘
  ↓
Analysis Tool
  ↓
Multi-source Evidence Fusion
  ↓
Claim-Evidence Verification
  ↓
Answer / Chart / Report
```

## 19. 工程边界（当前阶段的硬约束）

- `config/` 只承载行为配置，不写业务逻辑；
- 业务代码不得直接调用模型 SDK、不得直接实例化 Milvus / Neo4j 客户端，
  必须经 `src/core/` 的统一封装；
- 不允许 LLM 生成任意 Cypher，不允许执行任意用户 Python 代码；
- 新增技术或框架前必须先更新 `ADR.md`，不允许擅自扩张技术栈。

## 20. End-to-End Evaluation（Phase 5）

Phase 5 不新增 Agent 组件，只在既有链路（§18）上加一层评测框架，
由以下模块构成（详见 §10 / §11 / §13 / §16，此处只列 Phase 5 新增）：

```
data/eval/enterprise_tasks.jsonl  (480 条，GT 独立验证，provenance.verifier)
  ↓
src/evaluation/enterprise_systems.py   (SystemConfig / SYSTEMS)
  ↓ 参数化 build_graph（phase3/phase4/enable_kg/retrieval_mode）
src/graph/builder.py                    (既有，不改)
  ↓ 逐任务驱动
src/evaluation/enterprise_metrics.py    (分层指标：route/tool/answer/evidence/leakage/latency)
  ↓
artifacts/phase5/enterprise_eval_results.json   (逐条记录，失败保留分母)
artifacts/phase5/enterprise_eval_summary.json
artifacts/phase5/enterprise_eval_summary.md
```

- **无新增数据库 / 模型 / RAG / SQL / KG / Routing / Verification 实现**；
  Phase 5 只驱动并度量既有组件；
- **offline harness**：`LLM_FORCE_OFFLINE=1` + `backend="fake"`（RAG）
  + 无 Neo4j，确定性可复现；**online end-to-end**：live Milvus + Neo4j +
  LLM，`--offline` 不传即走在线模式；
- 两条主线在 artifact 中通过 `live_services` / `deterministic_mode` 字段
  明确区分，不混同。

## 21. 评测框架实现（`src/evaluation/`）

Phase 0 占位的 `dataset.py` / `metrics.py` / `runner.py` / `reporter.py`
在 Phase 5 落地为：

- `enterprise_metrics.py`：10 项指标（task success / answer exact /
  route acc / tool F1 / plan EM / evidence attribution /
  unsupported claim detection / critical leakage / latency p50-p95 /
  LLM call count），全部函数纯逻辑、无 live 依赖；
- `enterprise_systems.py`：`SystemConfig` 数据类 + `SYSTEMS` 常量
  （A/B/C + B1–B4 + 5 项消融），确定性可枚举；
- `scripts/run_enterprise_eval.py`：runner（`--system` / `--limit` /
  `--offline` / `--out`）；
- `scripts/run_enterprise_ablation.py`：Commit-3 全矩阵驱动；
- `scripts/analyze_enterprise_failures.py`：Commit-4 分组 + 失败分析。

## 22. 部署架构（Phase 7）

Phase 7 不改变 §1–§21 的运行时链路，只增加「如何把既有组件放进容器并接上持久化后端」。
默认行为保持内存 + `EAE_AUTH_MODE=off`；Compose 显式选择 PostgreSQL / MinIO / Trace。

### 22.1 Compose 拓扑

```
浏览器
  │  http://localhost:5173
┌─▼──────────────────────────────┐
│ frontend (nginx)               │
│  - 托管 Vite 静态产物           │
│  - /api、/health 反向代理       │
│  - SSE 不缓冲                  │
└─┬──────────────────────────────┘
  │ http://api:8000
┌─▼──────────────────────────────┐        ┌─────────────────────┐
│ api (FastAPI + LangGraph)      │───────▶│ postgres:16         │
│  entrypoint: 迁移 + 种子        │        │ 任务/报告/审计/审批  │
│  uvicorn                        │        │ 工作流/Trace/评测    │
└─┬──────────────────────────────┘        └─────────────────────┘
  │ 可选
  ├──────────────▶ minio（报告对象，失败回退 DB 副本）
  └──────────────▶ milvus / neo4j / redis（--profile full）
```

### 22.2 容器职责

| 容器 | 职责 | 健康检查 |
|---|---|---|
| `frontend` | nginx + SPA + 反代 | `wget http://127.0.0.1/` |
| `api` | FastAPI + 迁移 + 种子 | `GET /health` 返回 200 |
| `postgres` | 业务持久化 | `pg_isready` |
| `minio` | 报告对象存储 | `/minio/health/live` |
| `milvus`（可选） | 向量检索 | `/healthz` |
| `neo4j`（可选） | 知识图谱 | `cypher-shell RETURN 1` |
| `redis`（可选） | 预留 worker 队列 | `redis-cli ping` |

### 22.3 存储迁移矩阵

| 能力 | 本地默认 | Compose 部署 |
|---|---|---|
| 任务历史 | 内存 | PostgreSQL |
| 报告正文 | 内存 | PostgreSQL（+ 可选 MinIO 对象） |
| 工具审计 | 内存 | PostgreSQL |
| 审批队列 | 内存 | PostgreSQL |
| 工作流运行 | 内存 | PostgreSQL |
| 工作流检查点 | 内存 | PostgreSQL |
| Trace | 关闭 | PostgreSQL |
| 评测运行 | 内存 | PostgreSQL |
| 认证 | off | off / required（+ PostgreSQL） |
| 检索 | 真实 Milvus | fake（默认）/ `--profile full` 真实栈 |

### 22.4 启动顺序

1. `postgres` / `minio` healthy；
2. `api` entrypoint 等待 PG → `alembic upgrade head` → `src.auth.seed` →（可选）MinIO bucket；
3. `api` 启动 uvicorn；
4. `frontend` 启动 nginx（依赖 `api` started，不等待其健康，避免启动死锁）。

### 22.5 边界

- 部署不引入新的业务分支：所有后端切换都是既有配置项；
- API URL、响应结构、SSE 语义保持不变；
- 真实密码只来自环境变量，镜像与仓库不含密钥。
