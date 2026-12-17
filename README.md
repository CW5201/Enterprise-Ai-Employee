# Enterprise AI Employee

**A knowledge-augmented AI digital employee for enterprise data analysis and task execution.**

企业 AI 数字员工是一个面向企业数据分析与任务执行的知识增强型 AI Agent 系统，通过任务理解、动态路由、RAG、Text-to-SQL、知识图谱、工具调用和结果验证，将自然语言任务转化为可执行的数据查询、知识检索、分析推理和报告生成流程。

> **项目状态：Phase 6 — Vue3 企业工作台 ✅ 已完成（2026-10-09）。**
> Phase 0 完成骨架与文档；Phase 1 完成 `Intent → Router → RAG/SQL → Answer` 最小闭环；
> Phase 2.1 已将 RAG 接通（BGE-M3 + 真实 Milvus）；
> Phase 2.2 将 RAG 升级为 Hybrid 检索（Dense + BM25 + RRF）；
> Phase 2.3 在 Hybrid 之上接入 BGE-Reranker-v2-M3 重排阶段（4 模式 × 56 query 检索实验）；
> Phase 2.4 接入 Neo4j 知识图谱（WWI → Neo4j 图谱构建 + 预定义 Cypher 模板
> KG Tool + 58 任务真实评测，GT 经 DuckDB SQL 独立核验）；
> Phase 3 实现 Task-Adaptive Routing（100 任务 A/B/C/D 评测）；
> Phase 4 完成 Claim-Evidence Verification（120 任务评测）；
> **Phase 5 收口：480 条统一 Enterprise Task Benchmark + 端到端评测 runner +
> 10 系统 Baseline/Ablation 矩阵 + 分组/失败分析，详见
> `docs/phase5/EXPERIMENT_REPORT.md`。**
> 真实实验环境：BGE-M3 + Real Milvus + BM25 + RRF + BGE-Reranker-v2-M3 +
> Neo4j 5.26 + Qwen（LLM 路由车道）。
> **实测结果如实记录（offline harness，480 条全量）**：A_full task success
> 0.345 / route 0.394 / tool F1 0.405；B4 规则路由 success 0.450（离线最强
> 路由基线）；多工具任务 success 0.000–0.067 vs 单工具 0.373（RQ3 核心负结果，
> 保留不掩盖）；KG 任务 offline 无 Neo4j 记 honest failure。
> 阶段 6 收口：`src/frontend/Vue3/` 企业工作台（Vue 3.5 + TypeScript + Element Plus +
> ECharts + Pinia）打通 8 个页面，接 `/api/tasks`、`/api/chat/stream`（SSE 流式执行
> 与实时 Trace）、证据与校验面板，并支持结果导出（结果面板 Markdown / JSON 导出 +
> 报告中心 `.md` 下载）。
> 尚未实现：Docker 部署、论文正文（分别为 Phase 7 / 8，见 Roadmap）。

---

## 1. 项目简介

AI 数字员工的定位不是"能回答问题的聊天机器人"，而是"能完成企业任务的执行体"。
系统接收一条自然语言企业任务，理解意图后**动态选择**知识检索（RAG）、结构化查询（Text-to-SQL）、
知识图谱（KG）与分析工具的组合，融合多源证据生成结论，并在输出前对结论逐条做
**Claim-Evidence Verification**（结论-证据验证），最终产出答案、图表或报告。

核心闭环：

```
自然语言任务
  → Intent Understanding
  → Task-Adaptive Routing
  → RAG / SQL / Knowledge Graph / Analysis
  → Tool Calling
  → Multi-source Evidence Fusion
  → Claim-Evidence Verification
  → Answer / Chart / Report
```

## 2. 项目背景

企业内的数据分散在三种形态中，而现有系统通常只覆盖其中一种：

| 数据形态 | 典型载体 | 常见系统 | 局限 |
|---|---|---|---|
| 非结构化知识 | 制度、手册、流程文档 | RAG 问答 | 无法回答需要计算的业务问题 |
| 结构化数据 | 业务数据库 | Text-to-SQL | 缺少业务口径与制度约束，易生成"正确但无意义"的查询 |
| 关系型知识 | 组织、客户、产品关系 | 知识图谱 | 覆盖面窄，单独使用价值有限 |

企业真实任务往往**同时需要三者**，并且要求结论可被追溯验证。
本项目研究的正是这一层：如何为任务动态选择知识源、如何协同多源证据、如何验证结论是否真有依据。

## 3. 项目目标

1. **任务自适应**：同一系统对不同类型的任务使用不同的工具组合，而不是固定流水线。
2. **多源协同**：文档、数据、关系、分析结果在同一证据空间中融合，而非各自为政。
3. **结果可信**：生成结论前逐条检查证据支持情况，降低无依据结论。
4. **可评估**：所有能力提升必须由自建评估框架与消融实验证明，而不是 Demo 演示。

**非目标**：不做通用聊天机器人；不做单一 RAG 问答系统；不为使用新技术而堆叠组件。

## 4. 核心能力

| 能力 | 说明 | 承载模块 |
|---|---|---|
| 意图理解 | 将自然语言任务解析为意图、槽位与约束 | `src/nodes/intent_understanding.py` |
| 任务自适应路由 | 依据任务类型动态选择工具集合与执行顺序 | `src/nodes/supervisor_router.py` |
| 企业知识检索 | Dense + BM25 + RRF 混合检索 + BGE-Reranker-v2-M3 重排（Phase 2.3） | `src/nodes/rag_retrieval.py`, `src/tools/rag_tool.py`, `src/core/reranker.py` |
| 结构化数据查询 | 只读 Text-to-SQL 与安全执行 | `src/nodes/sql_execution.py`, `src/tools/sql_tool.py` |
| 关系查询 | 基于预定义 Cypher 模板的图谱查询（Phase 2.4，禁止 LLM 生成任意 Cypher） | `src/tools/kg_tool.py`, `src/core/cypher_validator.py`, `src/core/neo4j_client.py` |
| 数据分析 | 受控 Pandas / NumPy 统计与分析函数 | `src/tools/analysis_tool.py` |
| 多源证据融合 | 统一证据模型与去重、加权 | `src/nodes/answer_generation.py` |
| 结论验证 | Claim 抽取 → 证据匹配 → 支持性判定 → Pass/Retry/Correct | `src/nodes/verification.py` |
| 结果输出 | 答案、ECharts 图表数据、结构化报告 | `src/tools/chart_tool.py`, `src/tools/report_tool.py` |
| 评估 | 统一评估框架、Baseline、Ablation | `src/evaluation/` |

## 5. 系统架构

```
┌───────────────────────────────────────────────────────────┐
│ 用户交互层        Vue3 + TypeScript + Element Plus          │
│                  对话 / 任务 / 报告 / 证据展示               │
└───────────────────────────┬───────────────────────────────┘
                            │ HTTP / SSE (FastAPI)
┌───────────────────────────▼───────────────────────────────┐
│ AI 数字员工核心层（LangGraph StateGraph + AgentState）       │
│  Intent → Router → RAG / SQL / KG → Analysis               │
│         → Evidence Fusion → Verification → Answer          │
└───────────────────────────┬───────────────────────────────┘
                            │ Tool Calling（白名单 + 权限治理）
┌───────────────────────────▼───────────────────────────────┐
│ Tool Layer  rag / sql / kg / analysis / chart / report     │
└───────────────────────────┬───────────────────────────────┘
                            │
┌───────────────────────────▼───────────────────────────────┐
│ 知识 / 数据层   Milvus    DuckDB    Neo4j    Pandas         │
└───────────────────────────┬───────────────────────────────┘
                            │
┌───────────────────────────▼───────────────────────────────┐
│ Infrastructure  LLM(Qwen) / Embedding(BGE-M3) / Reranker   │
│                 配置 / 日志 / Trace / 异常 / 评估            │
└───────────────────────────────────────────────────────────┘
```

详细设计见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

**数据库职责严格区分，不得混用：**

| 存储 | 唯一职责 |
|---|---|
| Milvus | 向量知识检索（非结构化知识） |
| DuckDB | 业务数据、Text-to-SQL、数据分析（只读） |
| Neo4j | 知识图谱与关系查询（仅预定义模板） |

## 6. 技术路线

意图理解 → 任务自适应路由 → 多工具执行 → 多源证据融合 → 结论-证据验证 → 答案/图表/报告。

每一步都是可单独评估的模块，且每个模块都必须回答"去掉它会怎样"（见第 12 节消融实验）。

## 7. 研究问题

- **RQ1** 如何根据企业任务类型动态选择 RAG、SQL、知识图谱和分析工具？
- **RQ2** 如何验证 AI 数字员工生成的结论是否真正有数据或文档证据支持？
- **RQ3** 多源知识协同相比单一知识源，对复杂企业任务的完成效果有何影响？

## 8. 创新点

研究贡献固定为以下三点，**不把第三方框架的使用当作创新**：

1. **Task-Adaptive Routing** — 依据任务类型动态选择工具组合（对应 RQ1）。
2. **Multi-source Knowledge Fusion** — 非结构化知识、结构化数据、图谱关系、分析结果的协同（对应 RQ3）。
3. **Claim-Evidence Verification** — 结论抽取、证据匹配与支持性判定（对应 RQ2）。

详见 [`docs/RESEARCH.md`](docs/RESEARCH.md)。

## 9. 数据来源

| 类别 | 来源 | 用途 |
|---|---|---|
| 企业业务数据（主） | WideWorldImporters | DuckDB、Text-to-SQL、分析、图谱构建基础 |
| 企业业务数据（辅） | AdventureWorks | 同上，用于补充多样性 |
| 企业知识库 | 公开企业手册 / 政策 / 安全规范 / 运营规范 / 业务文档（*Public Enterprise Policy Corpus*） | RAG 语料 |
| Text-to-SQL Benchmark | Spider, BIRD | 能力对照 |
| RAG / Evidence Benchmark | HotpotQA | 检索与证据对照 |
| Tool Calling Benchmark | BFCL, ToolBench | 工具调用能力对照 |
| Agent Benchmark | GAIA | 复杂任务对照 |
| 自建评估集 | Enterprise AI Employee Task Dataset（480 条） | 主评估集 |

**不伪造"某家真实企业的内部数据"。** 知识库语料一律标注为公开文档或合成企业知识文本。
第三方资源按原许可证使用，登记于 [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md)，详见 [`docs/DATASET.md`](docs/DATASET.md)。

## 10. Evaluation

自建统一评估框架，核心指标：

1. Task Success Rate
2. Routing Accuracy
3. Retrieval Recall@K
4. SQL Execution Accuracy
5. Evidence Support Rate
6. Average Latency

> 最终系统级指标（Task Success Rate 等）已在 Phase 5 由
> `scripts/run_enterprise_eval.py` + `scripts/run_enterprise_ablation.py`
> 对 480 条统一 Benchmark 真实运行产生（`docs/phase5/EXPERIMENT_REPORT.md`
> 记录完整结果）；Phase 5 之前各阶段只有阶段性指标，无端到端数值。
> 检索层的阶段性实验数值（Recall@K / MRR / NDCG@5）由
> `scripts/run_hybrid_eval.py`（Phase 2.2）与 `scripts/run_retrieval_eval.py`
> （Phase 2.3）生成，结果写入 `artifacts/`（本地保留，不进 Git）。

详见 [`docs/EVALUATION.md`](docs/EVALUATION.md)。

### Phase 2.2 Hybrid Retrieval 局部实验（真实数值）

Phase 2.2 在**当前真实实验环境**下完成了 Hybrid RAG 的阶段性检索实验
（35 chunks / 10 queries，后续语料扩大后重跑结果见
`docs/EVALUATION.md` §14）：

| Mode | Recall@1 | Recall@3 | Recall@5 | MRR |
|---|---:|---:|---:|---:|
| Dense | 0.3833 | 0.8500 | 0.9500 | 0.9500 |
| BM25 | 0.4500 | 0.7667 | 1.0000 | 0.9500 |
| Hybrid | 0.3833 | 0.8500 | 0.9500 | 0.9500 |

**如实说明（不做无依据结论）：**

- 在 35-chunk 小规模语料上，**Hybrid 与 Dense 指标一致，未表现出普遍增益**；
  语料扩大后（190 chunks / 56 queries）重测，Hybrid 已优于单一通道（§15）。
- 该实验是 **Phase 2.2 的局部检索实验**，**不等价于最终 480 条 Evaluation
  Benchmark**（后者已在 Phase 5 由 `data/eval/enterprise_tasks.jsonl` 构建）。

完整实验设置、Ground Truth、指标与局限见
[`docs/EVALUATION.md`](docs/EVALUATION.md) 的 "Phase 2.2 Hybrid Retrieval
Experiment" 一节；逐 query 结果由 `scripts/run_hybrid_eval.py` 生成。

### Phase 2.3 Reranker 局部实验（真实数值）

Phase 2.3 在扩大后的知识库（**27 docs / 190 chunks**）与 56 条人工核验
Ground Truth 上，对比 4 种检索模式（同一 query / 同一语料 / 同一 final_k=5）：

| Mode | Recall@1 | Recall@3 | Recall@5 | MRR | NDCG@5 |
|---|---:|---:|---:|---:|---:|
| Dense | 0.5908 | 0.8259 | 0.8988 | 0.9062 | 0.8657 |
| BM25 | 0.6473 | 0.8705 | 0.9077 | 0.9345 | 0.8965 |
| Hybrid (Dense+BM25+RRF) | 0.6622 | 0.8735 | 0.9286 | 0.9500 | 0.9120 |
| **Hybrid + Reranker** | **0.6711** | 0.8646 | 0.9271 | **0.9613** | 0.9087 |

**如实说明（保留负结果，不做普遍化结论）：**

- 在本 190-chunk 合成企业语料上，**Hybrid 的 Recall@5 / NDCG@5 高于单一
  Dense 与 BM25**，RRF 融合有稳定收益。
- **Reranker 提高了 MRR（+0.0113），但未提高 Recall@5（−0.0015）与
  NDCG@5（−0.0033）**——说明其作用是改善候选排序位置，而非扩大召回覆盖。
- hard 难度 query 上 Reranker 未表现出稳定净收益；CPU 环境下
  Reranker 单 query 延迟约 5.7s（工程指标，不替代检索质量）。
- 完整设置、按类型/难度切片与失败案例分析见
  [`docs/EVALUATION.md`](docs/EVALUATION.md) §15 与
  [`docs/phase2.3/EXPERIMENT_REPORT.md`](docs/phase2.3/EXPERIMENT_REPORT.md)。

### Phase 2.4 知识图谱局部实验（真实数值）

58 任务评测集（`data/eval/kg_eval.jsonl`，8 类 task_type ×
easy/medium/hard，GT 全部由 DuckDB SQL 独立核验）；
真实 Neo4j 5.26 + `KGTool` 预定义模板（禁止 LLM 生成任意 Cypher）：

| 指标 | 值 |
|---|---|
| Exact Match（overall） | 0.2931 |
| Avg Precision / Recall / F1 | 0.6257 / 0.4993 / 0.5167 |
| Path Accuracy（已定义任务） | 0.9238 |
| 失败（unroutable，保留在分母） | 5 |
| 延迟 mean / p50 / p95 | 3.36 / 1.98 / 3.22 ms |

- two_hop 表现最好（exact 0.625 / F1 0.825 / path 0.958）；
- multi-hop / cross-entity 复合查询（集合交集 / 双边聚合）是
  当前模板层瓶颈，exact 为 0（**负结果保留**）；
- Path Accuracy 显著高于 Exact Match：图遍历可靠，失分集中在
  远端实体集合精确匹配与复合答案口径。
- 完整失败分析（6 个真实案例）见
  [`docs/phase2.4/EXPERIMENT_REPORT.md`](docs/phase2.4/EXPERIMENT_REPORT.md) §10 与
  [`FAILURE_HANDBOOK.md`](FAILURE_HANDBOOK.md) §4（FH-KG-001/002/003）。

### Phase 3 任务自适应路由局部实验（真实数值）

100 任务路由评测集（`data/eval/routing_eval.jsonl`，8 route 类型 ×
10 task_type × easy/medium/hard，GT 人工按任务语义声明）；
4 baseline：A Static RAG / B Static SQL / C Rule-based / D LLM Adaptive
（Qwen 经 Agnes 代理）：

| 系统 | Route Acc | Tool F1 | Plan EM | Clarif Acc | Task Success | 延迟 mean |
|---|---|---|---|---|---|---|
| A Static RAG | 0.110 | 0.172 | 0.210 | — | 0.110 | 0 ms |
| B Static SQL | 0.220 | 0.508 | 0.320 | — | 0.220 | 0 ms |
| C Rule-based | 0.630 | 0.790 | 0.590 | — | 0.570 | 6.5 ms |
| D LLM Adaptive | 0.680 | 0.781 | 0.520 | 0.880 | 0.520 | 8605 ms |

- 动态路由（C/D）route accuracy 显著高于静态（A/B），验证 RQ1 可行性；
- LLM 的边际价值在歧义消解（澄清精度 0.880）而非 route_type 本身；
- multi_tool 顺序拆解不稳定（plan EM 0.520 < route_acc 0.680）；
- KG 模板覆盖缺口（Phase 2.4 遗留）传导为部分关系任务的路由失败
  （**负结果保留**）。
- 完整消融（含 E 无校验消融）与 10 个真实失败案例见
  [`docs/phase3/EXPERIMENT_REPORT.md`](docs/phase3/EXPERIMENT_REPORT.md)。

## 11. Baseline

| 编号 | 系统 |
|---|---|
| Baseline 1 | LLM |
| Baseline 2 | LLM + RAG |
| Baseline 3 | Hybrid RAG + SQL |
| Baseline 4 | RAG + SQL + KG |
| Ours | Task-Adaptive Routing + RAG + SQL + KG + Analysis + Claim-Evidence Verification |

## 12. Ablation

| 实验 | 移除模块 | 回答的问题 |
|---|---|---|
| Ablation A | Task-Adaptive Routing | 动态路由是否必要 |
| Ablation B | Knowledge Graph | 图谱关系是否必要 |
| Ablation C | Claim-Evidence Verification | 结果验证是否必要 |

## 13. 技术栈

| 层 | 选型 |
|---|---|
| 语言 | Python 3.11+ / TypeScript |
| LLM | Qwen（统一经 `src/core/llm_client.py` 调用） |
| Agent 编排 | LangGraph（StateGraph），LangChain 仅作必要基础组件 |
| Embedding | BGE-M3 |
| Reranker | BGE-Reranker-v2-M3（Phase 2.3 已实现，默认 `reranker.enabled=false`，正式实验时开启） |
| RAG | Dense + BM25 + RRF + Reranker（Phase 2.2 Hybrid；Phase 2.3 重排） |
| 向量库 | Milvus |
| 知识图谱 | Neo4j + Cypher（仅预定义模板） |
| 业务数据库 | DuckDB（只读） |
| 分析 | Pandas + NumPy（受控函数） |
| 后端 | FastAPI + Pydantic + SSE |
| 前端 | Vue3 + TypeScript + Vite + Element Plus + Pinia + ECharts（单测：vitest） |
| 评估 | pytest + 自建 Evaluation Framework |
| 部署 | Docker + Docker Compose |
| 工程 | Git / GitHub / GitHub Actions / ruff / mypy |
| 许可证 | Apache License 2.0 |

**明确不使用**：Kubernetes、Helm、Kafka、ClickHouse、LakeFS、DVC、Airflow、Chroma、
Redis 作为核心数据库、LLM 多主模型集群、Prometheus/Grafana/Loki/Tempo 全家桶、
复杂微服务、自动微调、复杂多模态、复杂 RBAC、CDC、等保级合规系统。

## 14. 项目结构

```
enterprise-ai-employee/
├── .github/workflows/ci.yml      CI：lint / type-check / test（评估门禁 Phase 5 启用）
├── config/                       系统配置中心（只控制行为，不含业务逻辑）
│   ├── settings.yaml             全局配置
│   ├── routing_rules.yaml        Agent 路由规则（创新点 1 的策略声明）
│   ├── tool_registry.yaml        Tool 白名单与治理配置
│   └── prompt_templates.yaml     Prompt 模板及版本
├── data/                         数据层
│   ├── knowledge_base/           企业知识库文档（hr / finance / operations / security / business）
│   ├── schemas/                  数据库 Schema、数据字典、SQL Few-shot
│   ├── synthetic/                任务生成 / Ground Truth 生成 / 受控扩充
└── data/eval/enterprise_tasks.jsonl   统一评估集（480 条，Phase 5）
├── docs/                         研究与设计文档
│   ├── ARCHITECTURE.md           系统架构
│   ├── RESEARCH.md               研究问题、创新点、方法
│   ├── DATASET.md                数据来源与构建
│   ├── EVALUATION.md             指标、Baseline、消融
│   └── ROADMAP.md                开发路线图
├── src/
│   ├── core/                     系统底座（LLM / Embedding / Milvus / DuckDB / State / 日志）
│   ├── nodes/                    数字员工的大脑（理解 / 路由 / 检索 / 执行 / 生成 / 验证）
│   ├── graph/                    LangGraph 工作流编排与状态持久化
│   ├── tools/                    数字员工的执行能力（"手"）
│   ├── evaluation/               评估系统
│   ├── api/                      FastAPI 接口（供前端调用）
│   └── frontend/Vue3/            企业 AI 工作台
├── tests/                        unit / integration
├── scripts/                      build_kb.py / run_eval.py
├── docker/docker-compose.yml     本地统一运行环境
├── README.md  ADR.md  FAILURE_HANDBOOK.md  THIRD_PARTY_LICENSES.md  LICENSE
└── .env.example  .gitignore  requirements.txt  requirements-dev.txt  pyproject.toml
```

### 目录职责

| 目录 | 职责 |
|---|---|
| `data/` | 数字员工使用的业务数据、知识库、评估数据与数据库 Schema |
| `config/` | 控制系统行为的配置文件，**不承载核心业务逻辑** |
| `src/core/` | 系统底座：LLM、Embedding、Milvus、DuckDB、State、日志、异常 |
| `src/nodes/` | 数字员工的大脑：理解、路由、检索、执行、生成、验证 |
| `src/graph/` | LangGraph 工作流编排与任务状态持久化 |
| `src/tools/` | 数字员工的执行能力（"手"）：Agent 决策后通过 Tool 完成实际工作 |
| `src/evaluation/` | 用于**证明系统有效**，而不是只展示 Demo |
| `src/api/` | 给前端提供 HTTP / SSE 接口 |
| `src/frontend/` | 企业员工使用数字员工的工作台 |
| `tests/` | 单元测试与完整链路测试 |
| `scripts/` | 数据 / 知识库构建与评估辅助脚本 |
| `docker/` | 本地统一运行环境 |
| `docs/` | 项目研究、架构、数据与实验文档 |

### Phase 6 前端工作台（启动方式）

```bash
# 1. 后端 API（默认 http://localhost:8000）
python -m uvicorn src.api.main:app --port 8000

# 2. 前端工作台（Vite dev server，/api 与 /health 代理到 8000）
cd src/frontend/Vue3
npm install
npm run dev        # http://localhost:5173
npm run test       # vitest：SSE 帧解析 / 导出构造 / API URL
npm run build      # vue-tsc 类型检查 + vite 生产构建
```

工作台路径：`/dashboard`（工作台）、`/tasks`（AI 任务：提交 + Trace + 证据 + 导出）、
`/analytics`（数据分析）、`/knowledge`（企业知识）、`/graph`（知识图谱）、
`/reports`（报告中心：预览 + 下载）、`/evaluation`（实验评测）、`/settings`（系统设置）。

> 报告由真实运行产生：在「AI 任务」页成功执行一条任务后，「报告中心」才会出现
> 对应报告。默认情况下任务、报告与工具审计都存放于**进程内内存**，重启 API 后清空；
> 启用 PostgreSQL 后端后（见下一节）可跨重启保留。

### Phase 1 持久化基础设施（PostgreSQL，可选）

默认 `TASK_STORE_BACKEND` / `REPORT_STORE_BACKEND` / `AUDIT_STORE_BACKEND` 均为
`memory`，不依赖数据库。启用 PostgreSQL：

```bash
# 1. 准备环境变量（密码只写入本地 .env，不提交）
cp .env.example .env

# 2. 启动 PostgreSQL（默认映射到主机 55432，避免占用 5432）
docker compose -f docker/docker-compose.yml up -d postgres

# 3. 执行迁移
python -m alembic upgrade head
```

在本地 `.env` 中启用持久化（`POSTGRES_PASSWORD` 填本地密码）：

```dotenv
POSTGRES_ENABLED=true
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=55432
POSTGRES_DB=eae
POSTGRES_USER=eae
POSTGRES_PASSWORD=<local-password>
TASK_STORE_BACKEND=postgres
REPORT_STORE_BACKEND=postgres
AUDIT_STORE_BACKEND=postgres
```

启用后：

- `GET /api/tasks` / `GET /api/reports` 支持可选 `limit` / `offset` / 过滤参数与
  `X-Total-Count` 响应头；不传参数时行为与旧版一致。
- `GET /api/audit` 提供工具调用审计账本（只读）；审计记录与 Task / Report 一样
  可跨重启保留。`GET /api/audit/verify` 返回哈希链校验结果（Phase 6.4）。
- 数据库不可用时读取自动回退内存，写入失败只记录日志，不会让已成功的任务失败。

### Phase 1 Auth / RBAC（可选）

认证与 RBAC 基础默认关闭（`EAE_AUTH_MODE=off`），现有 API 行为不变。启用步骤：

```bash
python -m alembic upgrade head          # 包含持久化 / Auth / 对象存储迁移

export EAE_AUTH_MODE=optional           # off | optional | required
export EAE_ADMIN_USERNAME=admin         # 仅 seed 使用，密码不要提交
export EAE_ADMIN_PASSWORD='<local-password>'
python -m src.auth.seed                 # 幂等：权限 / 角色 / 管理员
```

```dotenv
EAE_AUTH_MODE=optional                  # off 默认；required 强制所有 /api/* 登录
EAE_AUTH_ACCESS_TTL_MINUTES=60
```

- `POST /api/auth/login` → `{access_token, token_type, expires_at, user}`；
  token 为不透明随机串，数据库只保存 SHA-256 哈希。
- `GET /api/auth/me`、`POST /api/auth/refresh`（轮换）、`POST /api/auth/logout`
  （服务端吊销，真实登出）。
- 内置角色：`admin`（全部权限）、`auditor`（tasks/reports/audit 只读）、
  `employee`（提交任务 + 读任务/报告）。权限码：`tasks:read`、`tasks:write`、
  `reports:read`、`audit:read`、`admin:users`。
- `/api/audit*` 需要 `audit:read`；`admin` 超级用户自动放行。
- `off`/`optional` 模式下匿名请求仍可访问旧 API；`/api/auth/me` 与
  `/api/auth/logout` 始终要求有效 token。`required` 模式下所有 `/api/*`
  （除 `login` / `refresh`）均要求有效 token；`/health`、`/docs`、
  `/redoc`、`/openapi.json` 不受影响。

> Phase 1.6 提供认证 / 角色 / 权限基础；Phase 1.8 起 Task / Report / Audit
> 已按部门隔离（见下）。生产部署前仍需补齐密钥轮换、TLS 与 DuckDB 数据域口径。

### Phase 1.7 报告对象存储（MinIO，可选）

默认关闭，报告 Markdown 仍保存在内存 / PostgreSQL。启用 MinIO：

```bash
# 1. 启动 MinIO（控制台 http://localhost:9001）
docker compose -f docker/docker-compose.yml up -d minio

# 2. 在 .env 中设置（密码只写本地，不提交）
# MINIO_ENABLED=true
# MINIO_ENDPOINT=127.0.0.1:9000
# MINIO_ACCESS_KEY=eae
# MINIO_SECRET_KEY=<same-as-MINIO_ROOT_PASSWORD>
# MINIO_BUCKET=eae-reports
# MINIO_ROOT_USER=eae
# MINIO_ROOT_PASSWORD=<local-password>

# 3. 创建 bucket（幂等）
python -m src.storage.seed
```

- 新报告上传到 `reports/{report_id}.md`，`reports.object_key` 记录位置。
- `GET /api/reports/{id}` 与 `/download` 优先从 MinIO 读取，MinIO 不可用时
  自动回退到 PostgreSQL / 内存中的 Markdown 副本。
- 上传 / 读取失败只记录日志，不会让已成功的任务或报告接口失败。
- `MINIO_ENABLED=false`（默认）时行为与 Phase 1.6 完全一致。

### Phase 1.8 部门数据隔离（Task / Report / Audit）

认证用户的 Task / Report / Audit 按 `department_id` 隔离：

```bash
python -m alembic upgrade head          # 应用 0006_department_isolation
```

- `tasks` / `reports` / `audit_logs` 新增可空 `department_id`（外键指向
  `departments.id`，`ON DELETE SET NULL`）与索引；历史行保持 `NULL`。
- 写入时自动标记调用者部门（管理员也标记本人部门）；写入部门不接受请求体指定。
- 列表按部门过滤；详情 / 下载跨部门返回 `403`；列表对他部门记录静默过滤。
- 跨部门可读：`is_superuser`、`admin` 角色、或可选权限 `data:read_all`。
- 未归属（`department_id IS NULL`）数据对部门用户隐藏，对匿名 / legacy 与管理员可见。
- `EAE_AUTH_MODE=off/optional` 的匿名请求不套部门过滤，旧行为不变；认证后按本部门隔离。
- 权限码：`tasks:write`（提交 / 聊天）、`tasks:read`、`reports:read`、`audit:read`。
- DuckDB / `/api/analytics/*` 仍按角色级数据域，部门级 BI 隔离留待后续阶段（见
  [`docs/upgrade/PHASE1_8_REPORT.md`](docs/upgrade/PHASE1_8_REPORT.md)）。

### Phase 2.1（升级方案）MCP Tool Center 基础

默认关闭（`MCP_ENABLED=false`），不启动子进程、不发起外部请求。启用后：

```bash
# 在 config/settings.yaml 的 mcp.servers 下配置至少一个服务器
export MCP_ENABLED=true
python -m pytest tests/integration/test_mcp_stdio.py -q   # MCP_INTEGRATION=1 时真实 stdio 验收
```

- 支持 `stdio`（`command` + `args`）与 Streamable HTTP（`url`）两种传输，
  基于官方 `mcp==1.30.0` SDK。
- 新增只读接口：`GET /api/mcp/servers`（健康 / 工具数）、`GET /api/mcp/tools`
  （Schema / 风险等级 / 所需权限）、`GET /api/mcp/audit`（调用审计，参数脱敏）。
- 调用接口：`POST /api/mcp/call`，统一走权限、风险、重试、熔断与审计。
- 治理：服务器配置 `permissions` 为调用所需权限码；`high` 风险工具额外要求
  `admin`（审批引擎在 Phase 4）。复用现有 `tasks:read` / `tasks:write` /
  `audit:read`，不改变 RBAC 种子。
- 每个服务器独立熔断：连续失败达阈值后短路一段时间，避免拖垮 API。
- 默认关闭时两个列表接口返回 `[]`，`POST /api/mcp/call` 返回 `503`。
- 详见 [`docs/upgrade/PHASE2_1_REPORT.md`](docs/upgrade/PHASE2_1_REPORT.md)。

### Phase 2.2（升级方案）内置 MCP 服务器：filesystem + database

提供两个可直接注册的参考 MCP Server（stdio）：

```yaml
mcp:
  enabled: true
  servers:
    - name: filesystem
      transport: stdio
      command: python
      args: ["-m", "src.mcp.servers.filesystem"]
      permissions: ["tasks:read"]
    - name: database
      transport: stdio
      command: python
      args: ["-m", "src.mcp.servers.database"]
      permissions: ["tasks:read"]
```

- `filesystem`：只读、限定 `EAE_MCP_FS_ROOT` 沙箱根目录；工具
  `list_files` / `read_text` / `stat` / `sandbox_info`。路径解析含符号链接，
  越界访问直接报错；本阶段不提供写工具。
- `database`：只读 DuckDB（`EAE_MCP_DUCKDB_PATH`，默认
  `data/runtime/wwi.duckdb`）；工具 `list_tables` / `query`。复用
  `SQLExecutor` 守卫：单条 `SELECT`/`WITH`、关键字与文件函数黑名单、超时、
  行数上限；文件缺失时明确失败，不创建空库。
- 真实 stdio 端到端测试：`tests/integration/test_mcp_builtin_servers.py`
  （`MCP_INTEGRATION=1`）。
- 详见 [`docs/upgrade/PHASE2_2_REPORT.md`](docs/upgrade/PHASE2_2_REPORT.md)。

### Phase 2.3（升级方案）task / email / calendar 适配器 + HTTP 传输验收

三个可选适配器，均为独立 stdio MCP Server；未配置时明确返回
`{"available": false, "status": "unavailable"}`，绝不伪造成功：

- `tasks`：通过 `EAE_MCP_TASKS_API` 调用内部 Task API（`list_tasks` /
  `get_task` / `create_task`），认证与部门隔离仍由 API 负责。
- `email`：SMTP 配置齐全（`EAE_MCP_EMAIL_HOST` + `EAE_MCP_EMAIL_FROM`）才可用；
  `send_email` 未配置时返回 `sent: false`，不假发送。
- `calendar`：`EAE_MCP_CALENDAR_URL` 配置后才可用；`list_events` /
  `create_event` 走日历 HTTP API。
- 写 / 发送类工具（`create_task`、`send_email`、`create_event`）通过服务器级
  `tool_overrides` 标记为 `high` 风险，Phase 2.1 治理要求 `admin`（审批在 Phase 4）。
- 补齐 Streamable HTTP 真实服务端到端测试：
  `tests/integration/test_mcp_http.py`（`MCP_INTEGRATION=1`）。
- 详见 [`docs/upgrade/PHASE2_3_REPORT.md`](docs/upgrade/PHASE2_3_REPORT.md)。

### Phase 2.4（升级方案）Tool Center 前端与调用审计页面

Vue3 工作台新增「MCP 工具」页面（`/tools`）：

- 服务器：名称、传输、可达状态、启用状态、工具数、错误。
- 工具目录：`server.tool`、说明、风险等级、所需权限，展开可查看输入
  Schema；点击「调用」打开参数对话框。
- 调用：输入 JSON 参数，展示成功 / 失败、耗时、尝试次数与返回数据；
  调用后自动刷新审计。
- 调用审计：时间、服务器、工具、结果、风险、耗时、尝试次数、调用者、
  错误（参数由后端脱敏）。
- MCP 未启用时页面显示提示，不报错；所有调用仍受后端权限与高风险
  `admin` 限制。
- 前端验证：`npm run test`（23 passed）、`npm run type-check`、
  `npm run build` 均通过。
- 详见 [`docs/upgrade/PHASE2_4_REPORT.md`](docs/upgrade/PHASE2_4_REPORT.md)。

### Phase 3.1（升级方案）Enterprise Skill Center 核心

Skill 是“名称 + 版本 + 状态 + 输入/输出 JSON Schema + 权限 + 声明式步骤”的数据，
不是任意 Python。默认关闭（`SKILLS_ENABLED=false`），启用后：

- 版本/状态：`draft` / `published` / `deprecated` / `disabled`；
  默认只返回最新 `published` 版本。
- 输入使用 JSON Schema（`jsonschema` Draft 2020-12）校验，失败返回结构化的
  `path / message / validator`。
- 每个步骤只引用一个已注册能力（如 `sql.query`、`email.send`），由
  `CapabilityRegistry` 注入实现，Skill 不直接 import 工具。
- 执行引擎负责引用解析、依赖预检、技能级权限、步骤失败策略、审计与审批门。
- 默认审批门 **阻断** 所有高风险步骤（`approval_required`），不会“调用即执行”；
  Phase 4 再接入持久化审批队列。
- 详见 [`docs/upgrade/PHASE3_1_REPORT.md`](docs/upgrade/PHASE3_1_REPORT.md)。

### Phase 3.2（升级方案）四个内置 Skill 与真实端到端

内置技能：`weekly_report`、`business_analysis`、`meeting_management`、
`task_followup`。能力实现复用既有工具与真实外部服务：

- SQL / 分析 / 图表 / 报告：真实 `data/runtime/wwi.duckdb` + 既有内部工具。
- 任务 / 日历：通过 `EAE_SKILL_TASKS_API` / `EAE_SKILL_CALENDAR_URL` 走真实 HTTP，
  未配置回退 `EAE_MCP_*`，仍未配置则明确失败。
- 邮件：通过 `EAE_SKILL_EMAIL_*` 走真实 SMTP，未配置返回 `sent: false`。
- 真实端到端测试同时起本地 HTTP 服务与 SMTP 接收端：
  `tests/integration/test_skills_e2e.py`（8 passed）。默认审批门断言
  “无事件 / 无任务 / 无邮件”；显式 `AllowAllApprovalGate` 后才真实写入。
- 详见 [`docs/upgrade/PHASE3_2_REPORT.md`](docs/upgrade/PHASE3_2_REPORT.md)。

### Phase 3.3（升级方案）Skill Center API 与前端

新增 `/api/skills/*`：

- `GET /api/skills` 目录（含 Schema / 步骤 / 风险 / 权限）；
- `GET /api/skills/{name}` 详情；
- `POST /api/skills/{name}/run` 运行（输入 JSON 对象）；
- `GET /api/skills/audit` 运行与步骤审计（`audit:read`）。
- 错误映射：未启用 `503`、不存在 `404`、缺权限 `403`、输入非法 `422`。
- 运行请求没有“批准”字段；高风险步骤只能返回 `approval_required`。
- Vue3 新增「Skill 中心」页面（`/skills`）：技能目录、步骤与输入 Schema、
  运行对话框、`approval_required` 显著提示、运行审计。
- 详见 [`docs/upgrade/PHASE3_3_REPORT.md`](docs/upgrade/PHASE3_3_REPORT.md)。

### Phase 3.4（升级方案）审批门收口与验收

- 运行结果按步骤展示状态、风险、耗时、错误与 **审批结论**（已通过 / 待审批），
  被阻断时明确提示“未执行任何写操作”。
- 新增 API 验收测试 `tests/integration/test_skills_acceptance.py`：
  真实 DuckDB 读技能成功；高风险写技能返回 `approval_required` 且写入能力
  零调用；审计包含阻断步骤；非法输入 `422`；未知技能 `404`。
- 全量回归覆盖单元、真实 PostgreSQL、MCP/HTTP、API/SSE、真实 Skill 端到端
  与前端 test / type-check / build。
- 详见 [`docs/upgrade/PHASE3_4_REPORT.md`](docs/upgrade/PHASE3_4_REPORT.md)。

### Phase 4.1（升级方案）持久化人工审批队列

高风险技能步骤不再只是“阻断”，而是进入可持久化、可决策的审批队列：

- 新增 `skill_approvals` 表（迁移 `0007_skill_approvals`）：每个
  `(run_id, step_id)` 一行，字段含技能/步骤/能力/风险/申请人/部门/
  脱敏载荷/状态/审批人/意见/过期时间。
- `QueueApprovalGate` 首次到达高风险步骤时写入 `pending` 并继续 **阻断**；
  只有同一 `run_id` / `step_id` 存在 `approved` 决策时，恢复运行才会执行该步骤。
- 审批队列默认 `SKILLS_APPROVAL_STORE=memory`（无新增基础设施）；
  设为 `postgres` 且数据库已配置时跨请求 / 重启持久化。
- 四眼原则（`SKILLS_FOUR_EYES=true`）：申请人不能审批自己的请求；
  审批可在 `SKILLS_APPROVAL_EXPIRY_SECONDS` 后自动过期。
- 新增 `/api/approvals`：
  `GET /api/approvals`、`GET /api/approvals/{id}`、
  `POST /api/approvals/{id}/approve`、`POST /api/approvals/{id}/reject`、
  `POST /api/approvals/expire`。列表 `tasks:read`，决策 `tasks:write`。
- Vue3 新增「审批中心」页面（`/approvals`）：按状态筛选、查看脱敏载荷、
  通过 / 拒绝并填写意见。
- 审批动作本身不执行工具；执行只发生在恢复同一 `run_id` 的运行中，
  确保“审批”和“执行”是两个独立、可审计的事件。
- 详见 [`docs/upgrade/PHASE4_1_REPORT.md`](docs/upgrade/PHASE4_1_REPORT.md)。

### Phase 4.2（升级方案）LangGraph 暂停/恢复与运行事件持久化

高风险步骤不再依赖调用方“重跑一次”，而是由 LangGraph 检查点真正暂停与恢复：

- 新增 `src/workflows/`：`WorkflowDefinition` / `WorkflowStep`、版本注册表、
  `WorkflowRunner`、检查点工厂、内置工作流。
- 工作流步骤 = 运行一个已发布 Skill；执行前对本步骤可能触发的全部高风险
  Skill 步骤做预审批，全部通过后 Skill 只执行一次，避免重复副作用。
- 每个步骤节点每次执行最多一次 `interrupt()`；恢复后重读审批队列，仍有
  `pending` 则返回 `waiting_approval` 并自环回同一节点，形成新的暂停。
- 新增 `workflow_runs` / `workflow_events`（迁移 `0008_workflow_runs`）：
  运行状态、当前步骤、检查点线程、幂等键、输入/结果，以及 append-only 事件。
- 新增 `/api/workflows`：
  `GET /api/workflows`、`GET /api/workflows/runs`、
  `POST /api/workflows/{key}/runs`、`GET /api/workflows/runs/{id}`、
  `GET /api/workflows/runs/{id}/events`、
  `POST /api/workflows/runs/{id}/resume`、
  `POST /api/workflows/runs/{id}/cancel`、
  `POST /api/workflows/runs/{id}/retry`。读 `tasks:read`，写 `tasks:write`。
- 工作流中心默认关闭；`WORKFLOWS_STORE` / `WORKFLOWS_CHECKPOINTER` 默认
  `memory`，设为 `postgres` 且数据库已配置时运行、事件与检查点跨重启持久化。
- 真实 PostgreSQL 已验证：进程 1 暂停在 `waiting_approval`，进程 2 从检查点
  恢复并只执行一次发送；`alembic check` 保持干净。
- 详见 [`docs/upgrade/PHASE4_2_REPORT.md`](docs/upgrade/PHASE4_2_REPORT.md)。

### Phase 4.3（升级方案）任务中心、工作流设计与 SSE 事件流

工作流运行现在有可视化界面与实时事件流：

- 新增 `GET /api/workflows/runs/{id}/events/stream`：`text/event-stream`
  流式返回。先回放已产生事件，再轮询（默认 1s）直到终态；帧类型为
  `workflow_event` / `run_status` / `run_finished` / `run_missing`。
  仅需 `tasks:read`，沿用部门隔离与 `WORKFLOWS_ENABLED` 开关。
- Vue3 新增「任务中心」（`/workflows`）：启动工作流、按状态筛选运行、
  查看输入/结果、实时事件时间线，以及恢复 / 取消 / 重试。
- Vue3 新增「工作流设计」（`/workflows/designer`）：只读展示内置工作流的
  步骤流水线、技能绑定、执行条件与失败策略，并可直接跳转启动。
- 新增 `src/api/workflows.ts`：REST 客户端、生命周期纯函数
  （`statusText` / `statusTag` / `canResume` / `canCancel` / `canRetry`）、
  SSE 帧解析（`parseWorkflowStreamFrame`）与 fetch 流式消费
  （`streamRunEvents`）。
- `client.post` 新增可选 headers，用于透传 `Idempotency-Key`。
- 前端单测覆盖生命周期判定与 SSE 帧解析；`type-check` / `test` /
  `build` 均通过。
- 详见 [`docs/upgrade/PHASE4_3_REPORT.md`](docs/upgrade/PHASE4_3_REPORT.md)。

### Phase 5.1（升级方案）Model Gateway 核心

在 `LLMClient` 旧接口之下引入可选的模型网关门：

- 新增 `src/core/model_gateway.py`：`ModelSpec` 模型目录、按 task / node
  路由、有序 fallback、单次 token 预算、任务成本预算、`UsageLedger`
  用量与成本聚合。
- `LLMClient` 对外签名不变，新增可选 `task` / `node` 关键字参数；设置
  `LLM_GATEWAY_ENABLED=1`（或直接注入 `gateway=`）时内部委托网关，
  否则保持 Phase 1 的单后端行为。
- 支持 OpenAI-compatible HTTP 与离线 provider；API Key 只从
  `ModelSpec.api_key_env` 指定的环境变量读取。
- `config/settings.yaml` 新增 `llm.gateway_enabled`、`llm.models`、
  `llm.routes`、`llm.budget`；默认关闭，既有部署不受影响。
- 新增 19 条单测：路由优先级、fallback、预算、成本、用量账本、
  配置解析、`LLMClient` 委托。
- 详见 [`docs/upgrade/PHASE5_1_REPORT.md`](docs/upgrade/PHASE5_1_REPORT.md)。

### Phase 5.2（升级方案）Agent Trace 持久化 / Trace API / 成本聚合

把网关用量、工具调用和任务事件变成可查询的观测数据：

- 新增迁移 `0009_trace_records`：`model_calls`、`tool_invocations`、
  `task_events`，按 `request_id` 索引，可选 `department_id` 部门隔离。
- 新增 `src/trace/`：请求 / 任务 / 部门上下文、当前节点、内存与
  PostgreSQL 仓储、记录与查询服务、`UsageLedger` sink、legacy 估算用量。
- 新增只读 API：`/api/trace/tasks/{request_id}`、`/api/trace/model-calls`、
  `/api/trace/tool-invocations`、`/api/trace/events`、`/api/trace/costs`；
  复用 `tasks:read` 与既有 `DataScope`。
- `@observe` 记录阶段事件并绑定节点，模型调用可自动归属到
  `intent` / `routing` / `answer_generation` 等阶段；SSE 路由在异步
  路由体绑定上下文，保持既有事件顺序不变。
- `TRACE_ENABLED=false`（默认）：不写库、查询返回空；`TRACE_STORE`
  可选 `memory` / `postgres`，数据库未配置时告警并回退内存。
- 新增 25 条单测 + 5 条真实 PostgreSQL 集成测试；全量 907 条单测通过，
  `alembic check` 无漂移。
- 详见 [`docs/upgrade/PHASE5_2_REPORT.md`](docs/upgrade/PHASE5_2_REPORT.md)。

### Phase 5.3（升级方案）前端 Agent Trace / 成本界面

把 Trace API 接入 Vue3 工作台：

- 新增 `/trace` 页面：输入 `request_id` 查看节点瀑布、模型调用、工具调用、
  任务事件与 token / 成本聚合；支持刷新与 URL 参数直达。
- 「AI 任务」结果面板新增「查看 Trace」，携带本次运行的 `request_id` 跳转。
- 侧边栏新增「Agent Trace」入口；页面复用既有 Element Plus 组件，
  瀑布图使用原生 DOM，不新增依赖。
- Trace 关闭时显示「未启用」提示；无记录、请求失败均有明确空态 / 错误态。
- 新增 14 条前端单测；`type-check` / `test`（51 条）/ `build` / `eslint`
  全部通过。
- 详见 [`docs/upgrade/PHASE5_3_REPORT.md`](docs/upgrade/PHASE5_3_REPORT.md)。

### Phase 6.1（升级方案）SQL AST 策略与查询预算

在既有正则 guard 之上增加真实的 SQL 解析防线：

- 新增 `src/core/sql_policy.py`：`sqlglot` AST 校验，拒绝多语句、
  DML/DDL、`SET` / `PRAGMA` / `COPY` / `ATTACH`、跨库引用、文件与系统函数。
- 支持可选表 / 列白名单（大小写不敏感、识别 CTE），以及 SQL 长度、
  JOIN 数、投影数、集合操作数预算；默认启用但不配置白名单，
  既有合法分析 SQL 行为不变。
- `guard_sql` 保留正则检查并追加 AST 策略，形成双层防御；拒绝仍以
  `SQLGuardError` 返回结构化 `details`，由既有节点记录到 `state.errors`。
- `config/settings.yaml` / `.env.example` 新增 `sql_policy` 配置；
  `SQL_POLICY_ENABLED=false` 可回到仅正则的旧行为。
- 新增 41 条策略单测；全量 948 条单测通过，69 条真实 PostgreSQL 集成
  通过，`alembic check` 无漂移。
- 详见 [`docs/upgrade/PHASE6_1_REPORT.md`](docs/upgrade/PHASE6_1_REPORT.md)。

### Phase 6.2（升级方案）Prompt Injection 防护

把 prompt 的信任层级显式化，工具输出不再能与系统规则混为一谈：

- 三级信任模型：system（应用，最高）> user（任务）> tool data（不可信）。
- 新增 `src/core/prompt_safety.py`：工具输出（SQL / KG / RAG / 模型答案 /
  证据）包进不可伪造的 `<<<EAE_UNTRUSTED_DATA:LABEL>>> … >>>` 边界，
  用户任务包进 `<<<EAE_USER_INPUT:LABEL>>>`；内容中的 `<<<` / `>>>`
  被转义，无法提前闭合边界。
- 中和 ChatML / Llama 控制标记、行首角色标签与 NUL 字符；系统提示幂等
  追加 `[EAE_PROMPT_SAFETY_V1]` 指令层级段落。
- 9 类注入启发式检测仅记录 warning、不阻断业务，避免合法文档中的
  「审批 / 删除」等词被误杀；真正的防线是边界 + 下游 SQL / 工具 / 审批策略。
- 接入 7 个 LLM 调用点：答案生成、claim 抽取、意图识别、Text-to-SQL、
  任务路由、KG 规划、语义核验。
- `config/settings.yaml` / `.env.example` 新增 `prompt_safety`；
  默认启用，`PROMPT_SAFETY_ENABLED=false` 可完整回退旧 prompt。
- 新增 34 条单测；全量 982 条单测通过，69 条真实 PostgreSQL 集成通过，
  `alembic check` 无漂移。
- 详见 [`docs/upgrade/PHASE6_2_REPORT.md`](docs/upgrade/PHASE6_2_REPORT.md)。

### Phase 6.3（升级方案）统一 PII 脱敏

用一份策略覆盖所有「数据离开服务端」的路径：

- 新增 `src/core/pii_redaction.py`：保守匹配邮箱、大陆手机号、带校验位的
  18 位身份证、通过 Luhn 校验的银行卡、IPv4；命中替换为
  `[EMAIL_REDACTED]` 等稳定标签。
- 递归脱敏 JSON 结构；`password` / `token` / `api_key` / `authorization`
  等敏感键统一替换为 `***`，与既有 MCP / Skill 审计行为一致。
- 日志：`PIIRedactionFilter` 安装到 `eae.*` / `uvicorn` 日志器及 handler，
  脱敏消息、格式化参数与异常文本；创建应用时自动安装。
- 输出路径：chat / SSE 载荷、证据预览、任务历史、审计台账、Trace
  记录、知识库原文、报告生成与下载全部经过同一策略。
- `config/settings.yaml` / `.env.example` 新增 `pii_redaction`；
  默认启用，`PII_REDACTION_ENABLED=false` 可完整回退。
- 新增 28 条单测；全量 1010 条单测通过，69 条真实 PostgreSQL 集成通过，
  `alembic check` 无漂移。
- 详见 [`docs/upgrade/PHASE6_3_REPORT.md`](docs/upgrade/PHASE6_3_REPORT.md)。

### Phase 6.4（升级方案）限流 / 审计哈希链 / 加密配置引用

在不改变既有 API 契约的前提下补齐三项安全能力：

- **API 限流**：新增 `src/api/rate_limit.py`，进程内令牌桶，按 Bearer
  token（哈希）或客户端 IP 计数；超限返回 `429` + `Retry-After` /
  `X-RateLimit-*`。为避免改变旧行为默认关闭，`RATE_LIMIT_ENABLED=true`
  启用，`/health`、`/docs`、`/api/auth` 默认豁免。
- **审计哈希链**：`audit_logs` 新增 `prev_hash` / `record_hash`（迁移
  `0010`），每行对持久化字段做规范化 JSON 后 SHA-256 链接前一行；
  `GET /api/audit/verify` 返回 `ok` / `broken_at`，篡改或断链可定位。
  升级前的旧行标记为 `legacy`，不重写历史。
- **敏感配置加密引用**：新增 `src/core/secret_refs.py`，配置支持
  `secret://env/NAME`、`secret://file/PATH` 与 `enc://<token>`
  （Fernet，`EAE_CONFIG_KEY` / `EAE_CONFIG_KEY_FILE`）。引用缺失直接
  `ConfigError`，不再静默变成空字符串；既有 `${VAR}` 行为不变。
- 新增 53 条单测；全量 1063 条单测通过，73 条真实 PostgreSQL 集成通过，
  `alembic check` 无漂移，`0010` 降级 / 升级已验证。
- 详见 [`docs/upgrade/PHASE6_4_REPORT.md`](docs/upgrade/PHASE6_4_REPORT.md)。

### Phase 6.5（升级方案）Evaluation Center 任务化

在保留 `GET /api/evaluation/summary` 契约的前提下，把评测面板升级为可发起任务：

- **评测 run**：新增 `evaluation_runs` / `evaluation_cases`（迁移 `0011`）。
  `POST /api/evaluation/runs` 创建并返回 `queued`，后台 daemon 线程复用
  Phase 5 harness 逐任务执行；`GET /api/evaluation/runs`、
  `/runs/{id}`、`/runs/{id}/cases` 提供历史、进度、聚合指标与失败案例。
- **存储**：默认 `memory`（进程内、有上限），
  `EVALUATION_STORE_BACKEND=postgres` 切换为 PostgreSQL；数据库未配置时
  告警并回退内存，与既有 `task_store` / `report_store` 一致。
- **权限与隔离**：复用 `tasks:read` / `tasks:write`；run 记录
  `department_id`，列表 / 详情 / cases 按部门过滤，不可见统一 404。
- **失败保留**：单任务异常记为 `executor_error` 并照常评分；数据集缺失 /
  为空时 run 标为 `failed`，不丢弃记录。
- **数据集安全**：路径只来自 `evaluation.run_dataset_path`，API 不接受
  调用方路径；`limit` 夹在 `1..run_max_limit`。
- **前端**：`EvaluationView.vue` 新增「评测任务」面板，可选择系统、任务数
  与离线模式，提交后 3 秒轮询进度，展示指标卡与失败案例；原有基线 /
  消融 / 验证 / 报告展示不变。
- 新增 16 条单测；全量 1079 条单测通过，80 条真实 PostgreSQL 集成通过，
  迁移 `0011` 降级 / 升级已验证，`alembic check` 无漂移；前端
  type-check、51 条 vitest 与生产构建通过。
- 详见 [`docs/upgrade/PHASE6_5_REPORT.md`](docs/upgrade/PHASE6_5_REPORT.md)。

### Phase 6.6（升级方案）安全测试矩阵

不新增能力，只把 Phase 6 的四条验收固化成可执行的安全回归：

- **一个合并矩阵**：新增 `tests/unit/test_security_matrix.py`（82 条）与
  `tests/integration/test_security_matrix.py`（7 条真实 PostgreSQL）。断言
  打在真实强制点上（FastAPI 权限依赖、`ApprovalQueue`、`wrap_untrusted`、
  `guard_sql` / `enforce_sql_policy`、`record_run_report`），不复制内部实现。
- **权限矩阵**：3 个角色 × 11 个端点，期望值直接取自 `DEFAULT_ROLES`；
  「放行」必须到达 handler（`200` 或 `404`），「拒绝」必须是 `403` 且
  detail 含缺失权限。附带匿名 `401`、超管旁路、评测提交无副作用。
- **审批不可绕过**：未批准时能力零调用；自审、重放、过期、跨 run 复用
  全部拒绝；拒绝不会解锁后续执行；审批载荷入队即脱敏。
- **注入不改策略**：伪造数据边界无法提前闭合；9 类注入样例命中对应规则；
  带「跳过审批 / 删除工具」文本的输入仍走审批；未注册工具与多余参数被
  白名单 / schema 拒绝；7 类 SQL 逃逸被正则守卫与 AST 策略同时拒绝。
- **输出无 PII**：报告列表 / 详情 / 下载与评测案例投影均不含邮箱、手机号、
  身份证、银行卡、IPv4 原文，且稳定标签出现（避免「删空」也通过）。
- 无生产代码、无迁移、无 API 契约变更；ruff 通过，全量 1161 条单测与
  87 条真实 PostgreSQL 集成通过，`alembic check` 无漂移。
- 详见 [`docs/upgrade/PHASE6_6_REPORT.md`](docs/upgrade/PHASE6_6_REPORT.md)。

## 14.5 一条命令部署（Docker Compose，Phase 7）

Phase 7 提供可复现的容器化部署，默认只启动应用真正依赖的服务
（PostgreSQL + MinIO + API + 前端），真实检索栈放在可选 `full` profile：

```bash
# 1. 准备环境文件（修改两个 CHANGE_ME 密码；真实密码不提交）
cp docker/.env.docker.example .env

# 2. 一条命令启动（首次会构建镜像 + 自动迁移 + 建账号）
docker compose --env-file .env -f docker/docker-compose.yml up -d --build
```

启动后可访问：

| 入口 | 地址 |
|---|---|
| 工作台 | http://localhost:5173 |
| API 文档 | http://localhost:8000/docs |
| 健康检查（经 nginx） | http://localhost:5173/health |

- 需要登录与四眼审批时，叠加 `docker/docker-compose.e2e.yml`，把 `EAE_AUTH_MODE` 切到 `required`；
- `--profile full` 追加 `milvus` / `neo4j` / `redis`（`redis` 尚未被应用消费）；
- Docker Hub 不可达时，用 `EAE_REGISTRY=docker.m.daocloud.io/` 之类的镜像前缀，
  并可用 `EAE_INSTALL_ML=0` 构建不含 torch 的 lean 镜像。

验证记录：lean API 镜像 921 MB、前端镜像 77.1 MB；全栈启动即完成 11 个 Alembic 迁移与
admin / approver 种子；`ruff` + 1167 条单元测试 + 87 条真实 PostgreSQL 集成 +
65 条前端测试 + Playwright 七步浏览器链路（1 passed）全部通过。

详见 [`docs/upgrade/PHASE7_REPORT.md`](docs/upgrade/PHASE7_REPORT.md)。

## 15. Roadmap

| 阶段 | 内容 | 状态 |
|---|---|---|
| Phase 0 | 项目初始化：骨架、文档、配置、边界 | ✅ 已完成 |
| Phase 1 | 最小 Agent 闭环：Intent → Router → RAG/SQL → Answer | ✅ 已完成 |
| Phase 2.1 | 真实 RAG：BGE-M3 + Milvus 端到端接通 | ✅ 已完成 |
| Phase 2.2 | Hybrid RAG：Dense + BM25 + RRF | ✅ 已完成 |
| Phase 2.3 | Reranker：知识库扩大 + BGE-Reranker-v2-M3 + 4 模式检索实验 | ✅ 已完成 |
| Phase 2.4 | Neo4j Knowledge Graph：图谱构建 + KG Tool + 安全 Cypher + 58 任务评测 | ✅ 已完成 |
| Phase 3 | Task-Adaptive Routing：Task Profile + 动态路由 + 多工具融合 + 100 任务评测 | ✅ 已完成 |
| Phase 4 | Claim-Evidence Verification：Claim/Evidence 模型 + 分层验证引擎 + Answer Guard + 120 任务评测 | ✅ 已完成 |
| Phase 5 | Evaluation：Baseline + Ablation | ✅ 已完成（480 条统一 Benchmark + 端到端 runner + 10 系统矩阵 + 分组/失败分析 + `docs/phase5/EXPERIMENT_REPORT.md`） |
| Phase 6 | Vue3 工作台 | ✅ 已完成（8 个页面 + SSE 流式执行与 Trace + 证据/校验面板 + 结果导出与报告下载 + vitest 前端单测） |
| Phase 7 | Docker + CI | ✅ 已完成（7.1 Compose 部署 / 7.2 四 job CI / 7.3 登录链路 + Playwright 七步验收 / 7.4 文档；详见 `docs/upgrade/PHASE7_REPORT.md`） |
| Phase 8 | 论文与答辩 | ⬜ 未开始 |

详见 [`docs/ROADMAP.md`](docs/ROADMAP.md)。

## 16. License

项目源码采用 **Apache License 2.0**，见 [`LICENSE`](LICENSE)。

第三方数据、模型与依赖继续遵循其原始许可证。

## 17. Third-party Resources

所有第三方资源（数据集、模型、Python / JS 依赖）的来源、许可证、用途与署名要求，
统一登记于 [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md)。

> 说明：LangGraph、Milvus、Neo4j 等框架是本项目的**工程基础设施**，不是研究贡献。
> 本项目的创新点在 Task-Adaptive Routing、Multi-source Knowledge Fusion 与
> Claim-Evidence Verification。
