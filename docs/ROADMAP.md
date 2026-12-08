# 开发路线图（ROADMAP）

> 状态：Phase 6 完成（2026-10-09）；Phase 5 / 4 / 3 / 2.4 / 2.3 / 2.2 / 2.1 / 1 / 0 完成并通过验收。
> 阶段顺序固定，不跳阶段。每个阶段有明确的完成标准，未达标不进入下一阶段。

---

## Phase 0 — 项目初始化 ✅

**目标**：把项目骨架、研究叙事和工程边界锁死。

内容：
- 目录结构、许可证、`.gitignore`、`.env.example`；
- Python 项目配置（`pyproject.toml`、`requirements.txt`、`requirements-dev.txt`）；
- 文档：`README.md`、`docs/ARCHITECTURE.md`、`docs/RESEARCH.md`、`docs/DATASET.md`、
  `docs/EVALUATION.md`、`docs/ROADMAP.md`；
- `ADR.md`、`FAILURE_HANDBOOK.md`、`THIRD_PARTY_LICENSES.md`；
- `config/*.yaml` 配置结构；
- `src/**` 接口占位（无业务逻辑）。

**完成标准**：所有关键文件存在；目录职责在文档中说清楚；技术栈全仓库一致。

**明确不做**：任何业务逻辑、任何实验、任何数据下载。

---

## Phase 1 — 最小 Agent 闭环 ✅

**目标**：跑通 `Intent → Router → RAG/SQL → Answer`。

内容（全部已实现）：
- `src/core/`：`state.py`（`AgentState` + 统一 `EvidenceItem` 模型 + append reducer）、
  `config_loader.py`（settings.yaml + routing_rules.yaml 的 typed 加载，支持 `${VAR}` 环境变量覆盖）、
  `llm_client.py`（OpenAI 兼容端点：Qwen / Agnes apihub 等，离线 backend 兜底；
  唯一 LLM 入口，支持本地 `.env` 注入密钥）、
  `exceptions.py`、`observability.py`（分项耗时）、`sql_executor.py`（只读 DuckDB + 语句白名单 + 行数上限 + 超时）、
  `vector_store.py`（Phase 1 进程内最小向量索引，Phase 2 切换 pymilvus 后端）；
- `src/nodes/`：`intent_understanding.py`（规则 fast lane + LLM 分类）、
  `supervisor_router.py`（最小策略）、`sql_execution.py`（Text-to-SQL + Schema + 数据字典 + Few-shot 上下文 + 安全执行）、
  `rag_retrieval.py`、`answer_generation.py`（仅基于证据作答 + 无证据诚实降级）、`clarification.py`；
- `src/tools/`：`base.py`（工具白名单注册表 + ToolResult）、`sql_tool.py`、
  `rag_tool.py`（dense 检索 + 本地语料 `data/knowledge_base/`，Phase 2 接 BGE-M3 + Milvus + Rerank）；
- `src/graph/builder.py`：最小 StateGraph + `DigitalEmployee` 入口；
- `src/api/main.py`：FastAPI `POST /chat` 最小接口；
- `scripts/import_wwi.py`：WideWorldImporters 官方 T-SQL DDL → DuckDB 方言转换 + 种子数据导入
  （官方维度表 3,364 行真实数据），自动生成 `data/schemas/*.yaml`（Schema / 数据字典 / Few-shot）；
- `scripts/generate_synthetic_seed.py`：合成业务种子数据（Sales_Customers / Purchasing_Suppliers /
  Warehouse_StockItems / Sales_Orders / Sales_Invoices / Sales_InvoiceLines，共 3,200 行，
  **明确标注 synthetic**，仅用于让 Text-to-SQL 在真实表结构上可查，不得当作真实业务指标）；
- 端到端测试 `tests/integration/test_sql_e2e.py` 与 `test_rag_e2e.py`。

**完成标准**：✅ 给定一条中文业务问题，系统走完全流程并返回带 SQL 结果 / RAG 证据的答案；
配置来自 `config/*.yaml`；LLM 调用只出现在 `llm_client.py`；12 项测试通过，ruff 全绿。

**Phase 1 边界（明确不做，留给 Phase 2+）**：
- 不使用 Neo4j 知识图谱、不做 Claim-Evidence 验证、不建评估框架、不做前端；
- RAG 用进程内最小向量索引 + 本地语料，BGE-M3 真实 Embedding 与 Milvus 服务端接入在 Phase 2；
  当前 `embedder.py` 支持本地 BGE-M3 模型路径（`EMBEDDING_MODEL` 环境变量），
  `EMBEDDING_FORCE_OFFLINE=1` 时走 hash fallback（CI 离线场景）；
- Text-to-SQL 走 LLM 生成（离线 backend 可 mock 跑通），SQL 安全校验已在 `sql_executor.py` 到位；
- `finance_expenses` 表为**明确标注的合成数据**；WWI 真实维度数据（Application_* 等 14 张表）
  已由 `import_wwi.py` 导入，业务大表（Customers/Orders/Invoices 等）由
  `generate_synthetic_seed.py` 合成补齐——两者来源不同，报告中需区分。

---

## Phase 2.1 — 真实 RAG（BGE-M3 + Milvus）✅

**目标**：把 RAG 真正接通——知识库文档 → Chunk → BGE-M3 → Milvus → Top-K 检索 →
Qwen 生成带来源的回答。本阶段使用**真实** BGE-M3 与 **真实** Milvus，
禁止用 hash/fake 兜底冒充正式功能。

内容（全部已实现）：
- `src/core/embedder.py`：BGE-M3 真实加载（支持本地模型目录，维度实测 1024）；
  正式模式模型加载失败时抛出 `EmbeddingUnavailableError`，**不做** hash 兜底；
  hash 嵌入器仅作为 `backend="fake"` 的测试模式显式保留；
- `src/core/vector_store.py`：`MilvusVectorStore`（pymilvus 3.x `MilvusClient`）+
  `FakeVectorStore`（测试模式）；统一 schema：
  `chunk_id / document_id / title / source / category / text / metadata_json / vector`；
  `connect / health_check / create_collection / insert / search / delete / size / drop`；
- `scripts/build_kb.py`：`data/knowledge_base/*.md` → 标题/段落切分 → BGE-M3 →
  Milvus 入库（collection 名称 / metric / index 全部读自 `config/settings.yaml`）；
- `src/tools/rag_tool.py`：`query → BGE-M3 → Milvus Top-K → RetrievalResult`，
  结果保留 `source / title / category / score`；
- `src/nodes/rag_retrieval.py`：读 `state.user_query` → 调 RAG Tool →
  写 `state.retrieved_context` / `state.evidence`；
- `src/nodes/answer_generation.py`：知识类回答只依据 `retrieved_context`，
  引用文档标题与 `chunk_id`；`response` 保留
  `evidence: [{source, chunk_id, score}]`；
- `GET /health`（`src/api/main.py`）：返回 `llm / embedding / milvus / database`
  分项健康状态，Milvus 分项含 `collection_name / entity_count / dimension /
  metric_type / index_type`；
- 测试：`tests/unit/test_embedder.py`、`tests/unit/test_vector_store.py`、
  `tests/unit/test_rag_tool.py`（fake 后端 + 参数校验 + 空结果 + 维度 + 结果格式），
  `tests/integration/test_real_milvus_rag.py`（真实 Milvus + BGE-M3 + LLM 全链路；
  Milvus 未启动时**明确 SKIP**，不以 mock 冒充）；
- 新增 `data/knowledge_base/hr/hr-0001-remote-work-policy.md`（合成）使"远程办公"
  类问题在知识库中可被真实召回。

**完成标准**（全部满足）：
- ✅ BGE-M3 真实加载（维度 1024 实测一致，向量已归一化）；
- ✅ Milvus 真实连接（`http://localhost:19530`，collection `enterprise_knowledge`）；
- ✅ collection 已创建（HNSW / IP）；现有 5 篇文档、35 个 chunk，`entity_count = 35 > 0`；
- ✅ 5 个真实 query 全部真实召回正确文档：差旅报销审批 / 可报销范围 / 采购流程 /
  远程办公规定 / 信息安全要求；
- ✅ 检索 → BGE-M3 → Milvus → Top-K → LLM 全链路无 hardcode 答案、无 fake 分数/来源；
- ✅ unit tests 通过；real integration 通过；文档已同步。

**本阶段明确不做**（留给 Phase 2.2+）：
- 不做 Hybrid RAG（BM25 稀疏检索、RRF 融合）；
- 不做 Reranker（BGE-Reranker-v2-M3 仅保留配置项，未启用）；
- 不做 Neo4j 知识图谱 / GraphRAG；
- 不做 Claim-Evidence Verification；
- 不修改 Phase 1 已稳定的 SQL / Intent / Router 核心逻辑。

---

## Phase 2.2 — Hybrid RAG（Dense + BM25 + RRF）✅

**目标**：把 Phase 2.1 的单一 Dense 检索升级为 Hybrid 检索——
`Query → (BGE-M3 → Milvus Dense) + (BM25 关键词) → RRF 融合 → Top-K`。
本阶段只实现 Hybrid RAG，正式 dense 侧仍走真实 BGE-M3 + 真实 Milvus。

内容（全部已实现）：
- `src/core/bm25_store.py`：`BM25Index`（中文 bigram + ASCII 分词，标准 Okapi
  BM25，k1=1.5 / b=0.75），`chunk_id` 与 Milvus 对齐，支持
  build / search / add / delete；
- `src/core/retrieval_types.py`：统一结果类型 `HybridHit`
  （`dense_score / dense_rank / bm25_score / bm25_rank / fusion_score`
  + source / title / text / metadata）与 `rrf_fuse()`
  （**基于 rank 的 Reciprocal Rank Fusion，k=60，不直接相加原始 score**）；
- `src/core/hybrid_retriever.py`：`HybridRetriever` 统一接口
  `search_dense / search_bm25 / hybrid_search`，`retrieval_mode` 支持
  `dense | bm25 | hybrid`；上层只调该接口，不直接操作 Milvus / BM25；
- `src/tools/rag_tool.py`、`src/nodes/rag_retrieval.py`：接入 hybrid 检索，
  结果保留来源；
- 实验：`scripts/build_hybrid_eval.py`（10 query 局部实验集
  `data/eval/hybrid_eval.jsonl`）+ `scripts/run_hybrid_eval.py`
  （自动计算 Recall@1/3/5 与 MRR，结果写入 `artifacts/evaluation/`）；
- 测试：`tests/unit/test_bm25.py`、`test_rrf.py`、`test_hybrid_retrieval.py`，
  `tests/integration/test_hybrid_rag.py`。

**完成标准**：
- ✅ Dense + BM25 + RRF 三通道统一接口可用，`retrieval_mode` 支持
  dense / bm25 / hybrid；
- ✅ 10 个真实 query 在真实 BGE-M3 + Milvus 下三模式各跑 top_k=5；
- ✅ 实测结果如实记录（见 `docs/EVALUATION.md` 第 14 节）：
  Dense R@5=0.95 / MRR=0.95；BM25 R@5=1.0 / MRR=0.95；
  **Hybrid 与 Dense 指标一致，未表现出普遍增益（如实保留，未调参造假）**；
- ✅ 单测 + 集成测试通过，ruff 全绿。

**本阶段明确不做**（留给 Phase 2.3+）：
- 不做 Reranker（BGE-Reranker-v2-M3 仍未启用）；
- 不做 Neo4j / GraphRAG / Claim-Evidence Verification；
- 不修改 Phase 1 的 SQL / Intent / Router，也不改 Phase 2.1 的真实 Milvus 行为；
- 不扩大语料、不把 10-query 局部实验当作最终 480 条 Benchmark。

---

## Phase 2.3 — Reranker（BGE-Reranker-v2-M3）✅

**目标**：在 Hybrid 结果上加入 cross-encoder 重排，并完成 4 模式检索实验。

内容（全部已实现）：
- 知识库扩大：`data/knowledge_base/` 5 → **27 篇文档 / 190 chunks**
  （全部合成，登记 source/license/document_id/category），
  重新入库 `enterprise_knowledge`（BGE-M3，1024-dim）；
- 检索实验集：`data/eval/retrieval_eval.jsonl`（**56 queries**，
  8 类 × easy/medium/hard + 人工核验 `expected_chunk_ids`），
  `scripts/build_retrieval_eval.py` 生成；
- `src/core/reranker.py`：BGE-Reranker-v2-M3 封装（真实模型加载、
  batch scoring、`score` / `rerank` 接口）；模型不可用时抛出
  `RerankerUnavailableError`，**无静默 fallback**（fake 仅限单元测试）；
- `src/core/hybrid_retriever.py`：`retrieval_mode` 新增 `hybrid_rerank`
  （Dense + BM25 → RRF → candidate_k → Reranker → final_k），
  原 dense / bm25 / hybrid 行为不变；`HybridHit` 新增
  `rerank_score / rerank_rank`；
- 配置：`config/settings.yaml` 的 `reranker`（**默认 `enabled=false`**，
  正式实验时置 true；candidate_k=20 / final_k=5 / batch_size=8）；
- 实验：`src/evaluation/retrieval_metrics.py`（Recall@K / MRR / NDCG@5）+
  `scripts/run_retrieval_eval.py`（4 模式 × 56 queries，指标由程序计算，
  结果写入 `artifacts/phase2.3/`，不进 Git）；
- 测试：`tests/unit/test_reranker_core.py`、`tests/unit/test_retrieval_metrics.py`；
- 文档：`docs/EVALUATION.md` §15、`docs/phase2.3/EXPERIMENT_REPORT.md`。

**完成标准**：
- ✅ 27 docs / 190 chunks 真实入库（`entity_count = 190`）；
- ✅ 56 条人工核验 Ground Truth（独立于任何检索系统输出）；
- ✅ BGE-Reranker-v2-M3 真实加载与 batch 重排（候选 → 最终 Top-K）；
- ✅ Dense / BM25 / Hybrid / Hybrid+Reranker 四模式同语料同 query 对比，
  56/56 全部完成，指标无 NaN（详见 `docs/EVALUATION.md` §15）；
- ✅ 实测结果如实记录，**保留负结果**：Reranker 改善 MRR（+0.0113）
  但未改善 Recall@5（−0.0015）/ NDCG@5（−0.0033）；hard 难度上无净收益；
- ✅ 单测 + 集成测试通过，ruff 全绿。

**本阶段明确不做**（留给 Phase 2.4+）：
- 不做 Neo4j / GraphRAG；
- 不做 Claim-Evidence Verification；
- 不做 Task-Adaptive Routing（动态路由）；
- 不把 56-query 局部实验当作最终 480 条 Benchmark。

---

## Phase 2.4 — Neo4j Knowledge Graph ✅（2026-09-30）

**目标**：关系型知识走 Neo4j（预定义 Cypher 模板），与 RAG / SQL 职责不混用。

**已交付**（全部真实实现 + 真实 Neo4j 实验）：

- ✅ **Neo4j 基础设施**：`src/core/neo4j_client.py`（连接 / health /
  read-only guard / 异常映射，密码走环境变量）、
  `src/core/neo4j_schema.py`（幂等约束/索引 DDL runner）；
- ✅ **图谱 Schema**：`config/neo4j_schema.yaml`（7 节点 / 8 关系 /
  7 约束 / 4 索引，以 WWI 真实 DuckDB schema 为准）；
- ✅ **图谱构建**：`scripts/build_kg.py` + `data/schemas/kg_mapping.yaml`
  （幂等 MERGE、`--reset` 只清 `__graph='eae'` 命名空间）；真实导入
  4,723 节点 / 3,880 关系，与 DuckDB 交叉核验通过；
- ✅ **KG Tool + 安全 Cypher**：`src/tools/kg_tool.py`（预定义模板，
  全部经 `src/core/cypher_validator.py` 校验，禁止 LLM 生成任意 Cypher）；
- ✅ **评测数据集 + 框架**：`data/eval/kg_eval.jsonl`（58 任务，
  GT 全部由 DuckDB SQL 独立核验）+ `src/evaluation/kg_metrics.py` +
  `scripts/run_kg_eval.py`；
- ✅ **真实实验 + 失败分析 + 阶段报告**：
  `docs/phase2.4/EXPERIMENT_REPORT.md`（exact match 29.31% / P 0.626 /
  R 0.499 / F1 0.517 / path accuracy 0.924；失败全部为模板路由/覆盖
  缺口与评测口径，**非 Neo4j 缺陷**；负结果保留）；
- `docs/RESEARCH.md` §12 记录 Phase 2.4 对 RQ3 的阶段性证据；
  `FAILURE_HANDBOOK.md` §4 登记 FH-KG-001/002/003 三条真实案例。

**本阶段明确不做**（留给 Phase 3 / 4）：

- 不做 Dynamic Routing（KGTool 由人工指定模板调用，agent 不自主选源）；
- 不做 Claim-Evidence Verification（图谱尚未作为融合证据源接入验证链路）；
- 不把"图谱 exact match 29.31%"外推为"图谱优于 SQL"——本实验只能证明
  "图谱作为关系型知识源可支撑多跳关系查询"。

---

## Phase 2 — Milvus RAG / DuckDB Text-to-SQL / Neo4j KG

**目标**：三种知识源的专用能力到位，职责边界不混用。

Phase 2 已按子阶段推进：Phase 2.1（真实 RAG，✅）→ Phase 2.2
（Hybrid RAG = Dense + BM25 + RRF，✅）→ Phase 2.3（Reranker，✅）→
Phase 2.4（Neo4j KG，✅）。

内容：
- `src/core/embedder.py`（BGE-M3）、`vector_store.py`（Milvus）—— ✅ Phase 2.1；
- `src/core/bm25_store.py` + `src/core/retrieval_types.py` +
  `src/core/hybrid_retriever.py`（BM25 + RRF 混合检索）—— ✅ Phase 2.2；
- `src/core/reranker.py` + `hybrid_retriever.hybrid_rerank_search`
  （BGE-Reranker-v2-M3 重排）—— ✅ Phase 2.3；
- `scripts/build_kb.py`：知识库切分、元数据写入、向量入库 —— ✅；
- `src/nodes/rag_retrieval.py`：Phase 2.2 已实现 Dense + BM25 + RRF；
  Rerank 留给 Phase 2.3；
- `src/nodes/sql_execution.py`：Text-to-SQL（Schema + 数据字典 + Few-shot）+ 安全校验；
- `src/tools/kg_tool.py`：预定义 Cypher 模板（禁止 LLM 生成任意 Cypher）—— ✅ Phase 2.4；
- 知识图谱构建：从 WideWorldImporters 抽取实体与关系导入 Neo4j —— ✅ Phase 2.4；
- `src/core/tool_registry.py`：工具白名单与权限校验；
- 验证 `data/schemas/*.yaml` 与真实数据库一致，并修正声明。

**完成标准**：三类问题（文档问答 / 数值查询 / 关系查询）分别由对应存储正确回答，
且每条答案都能给出证据来源。

**不做**：动态路由策略、验证、评估框架、前端。

---

## Phase 3 — Task-Adaptive Routing（创新点 1）✅（2026-09-30）

**目标**：路由从"固定链"变成"按任务类型动态选择"。

**已交付**（全部真实实现 + 真实评测）：

- ✅ **Task Profile / Routing Schema**：`src/core/routing_types.py`
  （TaskProfile / RoutingDecision / ExecutionStep，Pydantic 强校验）；
- ✅ **任务分类体系**：`config/routing_rules.yaml` v1.0
  （10 类 task_type + capability→tool 候选规则 + clarification 策略）；
- ✅ **Tool Capability Registry**：`config/tool_registry.yaml` v0.2
  （6 工具能力模型）；
- ✅ **Dynamic Router**：`src/nodes/task_router.py`（LLM 结构化 TaskProfile
  提议 + 规则引擎裁决 + 校验 + confidence gate；LLM 失败/畸形输出降级为
  clarification，绝不静默 fallback）；
- ✅ **Multi-tool execution + 结果融合**：`src/nodes/multi_tool_execution.py`
  （按 execution_plan 依赖顺序执行 sql/rag/kg/analysis，失败级联，
  结果互不覆盖）+ `src/tools/analysis_tool.py`（受控统计，无任意 Python）；
- ✅ **Routing 评测集 + Baseline**：`data/eval/routing_eval.jsonl`
  （100 任务，GT 人工声明）+ `src/evaluation/routing_metrics.py` +
  `scripts/run_routing_eval.py`（A Static RAG / B Static SQL /
  C Rule-based / D LLM Adaptive）；
- ✅ **真实实验**：C route_acc 0.630 / D 0.680（A 0.110 / B 0.220）；
  D tool F1 0.781 / plan EM 0.520 / clarification acc 0.880 /
  task success 0.520（负结果保留）；
- ✅ **消融 + 失败分析 + 报告**：`docs/phase3/EXPERIMENT_REPORT.md`
  （含 E 无校验消融 + 10 个真实失败案例）；
- `docs/RESEARCH.md` §13 记录 Phase 3 对 RQ1 的阶段性证据。

**本阶段明确不做**（留给 Phase 4 / 5）：

- 不做 Claim-Evidence Verification；
- 不做 480 条正式 Enterprise Task Benchmark（Phase 5）；
- 不实现"规则快车道优先 + LLM 兜底"的混合延迟策略；
- 不把 route_acc 0.68 外推为"动态路由普遍优于静态"或"多源融合已证明有效"。

---

## Phase 4 — Claim-Evidence Verification（创新点 3）✅（2026-09-30）

**目标**：结论在输出前被逐条验证。

**已交付**（全部真实实现 + 120 任务评测）：

- ✅ **Claim / Evidence 数据模型**：`src/core/verification_types.py`
  （`Claim` / `Evidence` / `VerificationResult`，Pydantic 强校验 +
  敏感信息 guard）；
- ✅ **Claim 提取**：`src/nodes/claim_extraction.py`（LLM structured
  output + schema validation，失败不 silent fallback）；
- ✅ **多源 Evidence 归集**：`src/core/evidence_adapter.py` +
  `src/nodes/evidence_collection.py`（统一 RAG/SQL/KG/Analysis →
  `Evidence[]`，去重，保留 provenance）；
- ✅ **分层验证引擎**：`src/core/claim_verifier.py`（exact / rule /
  semantic 三层 + 阈值读自 `config/settings.yaml`，不写死）；
- ✅ **Answer Guard**：`src/nodes/answer_guard.py`（supported /
  unsupported / conflict 分级，critical unsupported 可阻断）；
- ✅ **LangGraph 集成**：`build_graph(phase4=True)` 追加
  `claim_extraction → evidence_collection → verification → answer_guard`
  尾链，不改 Phase 1–3 路由 / 多工具执行；
- ✅ **API**：`/api/chat` 返回 `sources` / `verification` /
  `verification_summary` / `guard`（不暴露内部凭证 / stack trace）；
- ✅ **评测集 + baseline + ablation**：`data/eval/verification_eval.jsonl`
  （120 任务，GT 独立声明，故意混合 supported / unsupported /
  conflict）+ `scripts/build_verification_eval.py` +
  `scripts/run_verification_eval.py`（A No-Verification / B Rule-only /
  C Full / D LLM-only）；
- ✅ **实验报告 + 失败分析**：`docs/phase4/EXPERIMENT_REPORT.md` +
  `docs/phase4/FAILURE_CASES.md`（10 个真实失败案例，负结果保留）；
- `docs/RESEARCH.md` §14 记录 Phase 4 对 RQ2 的阶段性证据。

**完成标准**：每条输出结论带支持状态；无依据结论被标记而非静默
输出；无校验基线的 unsupported / critical leakage 可测且显著降低
（B: hallucinated-claim rate 1.0 → 0.025）。

**本阶段明确不做**（留给 Phase 5）：

- 不做 480 条正式 Enterprise Task Benchmark；
- 不在线跑 live BGE-M3 / LLM / 真实 RAG-KG 链路（Phase 4 评测为
  离线确定性 harness，在线表现属 Phase 5 范畴）；
- 不主张"Verification 消除了 hallucination"，只据实验讨论
  unsupported-claim leakage 是否降低。

---

## Phase 5 — Enterprise AI Employee End-to-End Evaluation ✅（2026-09-30）

**目标**：用统一 Benchmark + Baseline + Ablation + Failure Analysis
回答 RQ1–RQ3，收口整个项目的核心实验。

**已交付**（全部真实实现 + 真实运行）：

- ✅ **Enterprise Benchmark**：`data/eval/enterprise_tasks.jsonl`（**480 条**，
  10 类 task_type × easy/medium/hard × 单/双/三/四工具 + clarification），
  `scripts/build_enterprise_tasks.py` 生成、`scripts/validate_enterprise_tasks.py`
  校验；GT 由**独立** SQL / KB 包含 / 人工声明产生（`provenance.verifier`），
  先于系统输出固定，DB 漂移即构建失败；
- ✅ **End-to-End Evaluation**：`src/evaluation/enterprise_metrics.py`
  （分层指标：route / tool F1 / plan EM / answer exact / evidence attribution /
  unsupported-claim detection / critical leakage / latency 百分位 / LLM 计数）
  + `src/evaluation/enterprise_systems.py`（系统/消融矩阵）+
  `scripts/run_enterprise_eval.py`（真实组件驱动，失败保留分母，
  offline/online 明确区分）；
- ✅ **Baselines**：A 完整 / B 去验证 / C 静态无验证 / B1 LLM-only /
  B4 规则路由（B2/B3 需 live Milvus，offline 记录 skipped_with_reason）；
- ✅ **Ablation**：w/o Dynamic Routing / KG / Hybrid / Reranker / Verification
  （`scripts/run_enterprise_ablation.py`）；
- ✅ **Failure Analysis**：`scripts/analyze_enterprise_failures.py`
  （按 task_type / difficulty / tool-composition 分组 + 40 条真实失败案例 +
  跨阶段 Failure Taxonomy）；
- ✅ **Research Conclusions**：`docs/phase5/EXPERIMENT_REPORT.md`
  （18 节，含结果表 / RQ1–RQ3 结论 / 局限 / 可复现）。

**完成标准**：全部指标由真实运行产出、可追溯到逐条结果；负结果保留。

**本阶段明确不做**（留给 Phase 6+）：

- 不进 Phase 6 前端、不进 Phase 7 Docker、不开始论文正文大规模写作；
- 不把 offline harness 结果外推为 online 端到端性能（§17 Limitations）；
- 不主张"系统全面优于所有方法"，只据本数据集与配置讨论。

**真实结果摘要**（offline harness，480 条全量，详见 `docs/phase5/`）：

- A_full：task success 0.345 / route 0.394 / tool F1 0.405 / P95 412ms；
- B4 规则路由：success 0.450（离线最强路由基线）；
- w/o Dynamic Routing：success 0.008（唯一有真实下降的消融）；
- 多工具任务 success 0.000–0.067 vs 单工具 0.373（RQ3 的核心负结果）。

---

## Phase 6 — Vue3 工作台 ✅（2026-10-09）

**目标**：企业员工可用的工作台——非技术用户可独立完成任务提交、过程查看与结果导出。

**已交付**：

- ✅ **前端工程**：`src/frontend/Vue3/`（Vue 3.5 + TypeScript + Vite + Element Plus +
  Pinia + vue-router + ECharts）；`npm run build`（含 `vue-tsc`）通过；设计令牌与共享
  页面/卡片骨架集中在 `src/assets/styles.css`，视图只声明自身特有样式；
- ✅ **8 个页面**：工作台 Dashboard / AI 任务（对话提交 + 执行 Trace + 证据 + 校验 +
  工具调用）/ 数据分析（DuckDB BI 聚合 + ECharts）/ 企业知识（KB 检索 + 正文预览）/
  知识图谱（实体、关系 + ECharts 图）/ 报告中心（列表 + 预览 + 下载）/
  实验评测（Phase 5 基线/消融指标）/ 系统设置（只读运行配置）；
- ✅ **SSE 流式执行**：`POST /api/chat/stream` 的帧由前端按 SSE 规则重组（跨 chunk
  边界安全、坏帧跳过），实时渲染 task_started → routing → tool_* → verification →
  guard → answer → completed 的 Trace；用户取消按“安静停止”处理，不误报为失败；
- ✅ **证据与验证可视化**：`EvidencePanel.vue` 展示命中来源、SQL、图谱证据与
  claim 级验证结论（支持 / 不支持 / 冲突）；
- ✅ **结果导出（两条独立路径）**：
  - 服务端报告：每次成功运行经 `src/tools/report_tool.py` 装配为 Markdown
    （任务 / 答案 / 证据来源 / 校验结论），`GET /api/reports` 列表、
    `GET /api/reports/{id}` 预览、`GET /api/reports/{id}/download` 下载 `.md`。
    报告只由真实运行产生，披露规则是“不超出该次 API 响应已返回的内容”；
  - 前端导出：结果面板可直接把当前运行导出为 Markdown / JSON；
- ✅ **接口面**：`/api/tasks`、`/api/chat`、`/api/chat/stream`、`/api/knowledge/*`、
  `/api/graph/*`、`/api/reports*`、`/api/analytics/*`、`/api/evaluation/*`、`/health`；
- ✅ **测试**：后端 `tests/unit/test_phase6_api_routes.py`、`test_phase6_sse.py`、
  `test_report_tool.py`、`tests/integration/test_phase6_real_flows.py`；
  前端 `npm run test`（vitest：SSE 帧解析 / 导出构造 / API URL 解析）。

**完成标准**：非技术用户可独立完成任务提交、过程查看与结果导出 —— 已满足：
提交（AI 任务页）→ 过程（SSE Trace）→ 证据与校验（证据面板）→ 导出（结果面板的
Markdown/JSON 导出，或报告中心的 `.md` 下载）。

**本阶段明确不做**（如实记录，留给 Phase 7+）：

- 报告与任务存储为进程内内存（沿用 Phase 6.2 的选择，不引入新 DB 依赖）：
  重启 API 后列表清空，这是已知限制而非缺陷；
- 不做报告持久化与 PDF/Word 模板化导出、不做多用户与鉴权、不做 i18n；
- 前端只做逻辑单测（vitest），不做组件级渲染/E2E 测试；不声称视觉与交互
  达到生产 SaaS 水平，仅按 Phase 6 视觉规格（浅色、克制蓝、小圆角、
  信息密度优先）收口。

---

## Phase 7 — Docker + CI

**目标**：一条命令启动全栈，CI 覆盖质量门禁。

内容：
- `docker/docker-compose.yml`：Milvus、Neo4j、API、前端；
- `docker/Dockerfile.api` 与前端构建；
- 环境变量与数据卷配置；
- CI 完善：ruff / mypy / pytest / 评估门禁；
- 启动文档与最小复现说明。

**完成标准**：干净环境下按文档可启动并跑通一条端到端任务。

---

## Phase 8 — 论文与答辩

**目标**：把研究讲清楚。

内容：
- 论文章节：背景 → 相关工作 → 方法（三个创新点）→ 实验（Baseline / Ablation）→ 结论与局限；
- 结果表格与图表全部来自 Phase 5 的真实运行；
- 局限与效度讨论（数据来源、规模、单机环境）；
- 演示脚本与答辩材料。

**完成标准**：论文中的每个数字都能指向仓库中的一次具体运行。

---

## 阶段依赖与纪律

```
Phase 0 → Phase 1 → Phase 2 → Phase 3 → Phase 4 → Phase 5 → Phase 6 → Phase 7 → Phase 8
                     └──────── 可并行：Phase 6 前端可在 Phase 3 后提前启动 ────────┘
```

- 每个阶段结束更新 `README.md` 的 Roadmap 状态；
- 新增技术 / 框架必须先更新 `ADR.md`；
- 任何阶段都不得跳过文档更新，尤其是评估相关结论。
