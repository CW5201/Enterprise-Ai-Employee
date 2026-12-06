# 真实 AI 集成验收报告（Live Integration Report）

> 日期：2026-12-06
> 范围：现有 Phase 0–6 功能的真实外部依赖验收（LLM / BGE-M3 / Milvus / Neo4j / DuckDB），不包含 PostgreSQL、MCP、Skill、Workflow、Approval、RBAC 等 2.0 模块。
> 原则：不使用 Mock 掩盖问题；单元测试中的 fake/hash 后端均为测试模式且明确标注；外部服务不可用时如实记录阻塞原因。
> 凭据：API Key、Milvus 密码、Neo4j 密码只通过环境变量注入，未写入本报告、代码或 Git。

## 结论摘要

- **真实 LLM、BGE-M3、Milvus、Neo4j、DuckDB 全部连通并完成真实调用。**
- **RAG、Text-to-SQL、多源融合、SSE、`/health` 均通过真实端到端验证。**
- **KG 工具链（25 个只读模板）与“显式路由注入”的 KG 全链路通过**；但**自然语言问题不会自动路由到 KG**，当前会落到 SQL。这是本轮最重要的未完成项。
- 本轮修复了 6 类真实缺陷（图谱显示名/ID、结构化 JSON 解析与重试、fake 后端误加载真实 Embedding、KG 证据融合崩溃、KG 答案不消费图谱结果、KG 证据正文缺少记录导致验证误判）。
- 回归结果：**单元测试 530 passed；真实集成测试 15 passed；Ruff 0 错误。**

---

## 1. 验收目标、范围与约束

### 1.1 目标

验证现有系统在**真实外部服务**下是否可用，而不是在 fake/mock 下“看起来可用”：

1. 真实 LLM：意图识别、结构化输出、Text-to-SQL。
2. 真实 Embedding：BGE-M3 的维度、归一化与语义区分。
3. 真实 Milvus：写入、集合 schema、Dense 检索。
4. 真实检索链路：Dense / BM25 / RRF / Reranker。
5. 真实 Neo4j：图谱规模、只读查询、API。
6. 真实 KG 工具链与图谱数据消费。
7. 端到端：RAG、SQL、KG、多源融合、SSE。

### 1.2 约束

- 只验证和修复现有功能；未开发任何 2.0 新模块。
- 不更换技术栈、不改无关依赖、不删除既有测试。
- 外部服务无法启动时必须记录阻塞，而不是用 mock 替换。

---

## 2. 验收环境与外部依赖

| 组件 | 实际配置 | 状态 |
|---|---|---|
| LLM | OpenAI 兼容端点，模型 `agnes-2.5-flash`，Key 来自 `.env` 环境变量 | 真实在线 |
| Embedding | 本地 `F:\mode\bge-m3-safetensors`（sentence-transformers） | 真实加载 |
| Reranker | 本地 `F:\mode\bge-reranker-v2-m3` | 真实加载 |
| Milvus | 远程 `47.120.58.250:19530`，隔离集合 `eae_verify_kb` | 真实在线 |
| Neo4j | 本地 Docker 容器 `eae-neo4j`，`bolt://127.0.0.1:7687` | 真实在线 |
| DuckDB | 项目数据文件 `data/runtime/wwi.duckdb` | 真实可用 |
| Python | 3.11.9；sentence-transformers 5.6.0；torch 2.13.0+cpu | — |

说明：

- 远程 Milvus 上已有其他项目的集合。为避免覆盖既有数据，本次 KB 写入使用**独立集合 `eae_verify_kb`**，未改动 `enterprise_knowledge`、`kb_chunks`、`kb_item_names`、`agent_knowledge`。
- 项目 `.env` 来自另一项目，其中 `EMBEDDING_MODEL=text-embedding-v4` 会覆盖本项目默认值；启动后端/脚本前显式注入 `EMBEDDING_MODEL=F:\mode\bge-m3-safetensors` 等变量。
- Docker Desktop 在长时间空闲时仍可能自行退出；已启用看护脚本 `docker_watchdog.ps1` 自动重启 Docker 并恢复 `eae-neo4j`。这是外部环境问题，不是应用缺陷。

---

## 3. 真实 LLM 集成

### 3.1 连通性

- `LLMClient.offline = false`
- 实际后端：`_QwenOpenAIBackend`
- 实际模型：`agnes-2.5-flash`
- `/health` 返回：`llm = ok`

### 3.2 结构化输出压力测试（真实网络）

对 4 类问题各发起一次真实结构化调用（`generate_structured`，Pydantic 校验）：

| 问题 | 期望工具 | 实际工具 | 置信度 | 耗时 |
|---|---|---|---|---|
| 查询订单数量最多的前 5 个客户 | sql | sql | 0.95 | 6.57s |
| 公司差旅报销政策里住宿标准怎么规定 | rag | rag | 0.95 | 3.08s |
| 沿着供应链关系找出 Gustavo Achong 的供应商 | kg | kg | 0.92 | 4.02s |
| 统计最近三个月销售额并分析增长趋势 | analysis | analysis | 0.82 | 2.98s |

结果：**4/4 成功，工具选择全部正确**。模型即使被要求“只返回 JSON”，仍可能夹带说明文字；本轮修复后可自动提取首个 JSON 对象，并在空响应/截断时重试。

### 3.3 解析边界用例

| 输入 | 结果 |
|---|---|
| 纯 JSON | 通过 |
| ```json 围栏 | 通过（去围栏） |
| “Here is the result: {...}” | 通过（提取 JSON） |
| `{...} hope this helps` | 通过（忽略尾随文本） |
| JSON 数组 | 通过 |
| 空字符串 | 拒绝（`JSONDecodeError`） |
| 截断 JSON | 拒绝（`JSONDecodeError`） |

### 3.4 Text-to-SQL

- 真实 LLM 生成 SQL，在 DuckDB 真实执行。
- 问题“查询订单数量最多的前 5 个客户名称及订单数”返回真实 5 行结果（如 Dalton Perez 28、Mason D Roberts 28、Jason L Griffin 27 等）。
- 端到端状态：`verified`，SQL 工具 `ok=true`。

---

## 4. BGE-M3 Embedding 真实验证

| 指标 | 实测值 |
|---|---|
| 模型加载 | 3.8s |
| 单条 Embedding | 1.83s |
| 输出维度 | **1024** |
| L2 范数 | **1.0**（已归一化） |
| 语义相关句余弦 | **0.7459** |
| 语义无关句余弦 | **0.4902** |

结论：BGE-M3 真实加载、维度与配置一致、语义区分明显，不是 hash fallback。

---

## 5. Milvus 真实写入与集合验收

- 构建命令：`python scripts/build_kb.py --rebuild`
- 集合：`eae_verify_kb`
- 文档数：**27**
- Chunk 数：**190**
- 写入条数：**190**
- Embedding 耗时：**52.2s**
- 维度：**1024**
- 索引/度量：**HNSW / IP**
- `entity_count = 190`

`/health` 的真实返回：

```json
{
  "milvus": "ok",
  "milvus_details": {
    "backend": "milvus",
    "collection": "eae_verify_kb",
    "uri": "http://47.120.58.250:19530",
    "dimension": 1024,
    "metric_type": "IP",
    "index_type": "HNSW",
    "entity_count": 190
  }
}
```

---

## 6. 检索链路（Dense / BM25 / RRF / Reranker）

查询：“公司差旅报销政策里对住宿标准是怎么规定的？”

| 模式 | Top-1 文档 | 关键分数 | 耗时 |
|---|---|---|---|
| Dense | 《员工差旅与费用报销管理制度》 | 0.6531 | 0.29s |
| BM25 | 同文档 | 40.4354 | — |
| Hybrid RRF | 同文档 | fusion_score 0.0328 | — |
| Hybrid + Reranker | 同文档 | rerank_score **0.8383** | — |

其他实测：

- 检索器初始化（BGE-M3 + Reranker + BM25 索引）：20.8s。
- BM25 文档数：190，与 Milvus chunk 数一致。
- Reranker 能把 Dense 排名第 15 的片段提升到 `rerank_rank = 3`，说明不是简单透传排序。

结论：**Dense、BM25、RRF、Reranker 四段均真实工作。**

---

## 7. Neo4j 图谱构建与只读查询

### 7.1 图谱规模

| 指标 | 实测值 |
|---|---|
| 节点数 | **121,796** |
| 关系数 | **305,933** |
| 健康检查 | `ok=true`，延迟约 1691ms |
| 标签/关系类型 | 完整（Customer / Order / Invoice / StockItem / Supplier / City 等） |

### 7.2 图谱 API 修复与验证

修复前：

- `/api/graph/entities` 返回 `id=""`。
- `/api/graph/relations` 返回 `target=null`（Order/Invoice 没有 `name` 属性）。
- 进一步发现 Order 节点同时带 `customer_id`，若按属性顺序回退会显示成 `Customer #29484`。

修复后真实返回：

```json
[
  {"id": "29484", "name": "Gustavo Achong", "type": "Customer"},
  {"source": "Gustavo Achong", "type": "PLACED", "target": "Order #50756"},
  {"source": "Gustavo Achong", "type": "PLACED", "target": "Order #49495"}
]
```

结论：实体 `id` 非空，关系目标显示为正确的 `Order #...`，前端力导向图不再出现 `null` 节点。

---

## 8. KG 工具链与图谱端到端

### 8.1 KG 工具链（真实 Neo4j）

- 预定义只读模板：**25 个**。
- 参数化查询：客户订单、订单商品、商品供应商、客户-订单-商品路径、订单发票等全部成功。
- `find_customer_orders(29484)` 返回 **7 行**真实订单。
- 只读防护：`CREATE (x:Evil {id:1})` 被拒绝（`Neo4jReadOnlyViolation`）。
- 名称查询、关系存在性查询均成功。

### 8.2 KG 全链路（显式路由注入）

由于自动路由缺口（见 8.3），使用 `build_graph(..., router_node=FixedRouter, executor_node=MultiToolExecutionNode)` 注入一个确定的 KG 步骤：

```json
{
  "template_id": "customer_orders",
  "parameters": {"customer_id": 29484}
}
```

真实结果：

- KG 工具：`success=true`，`query_type=customer_orders`，**7 条记录**。
- 证据层：`evidence_v4` 生成 1 条 KG 证据（`kg:customer_orders`，含 7 条记录正文）。
- 答案层：真实 LLM 基于 7 条订单生成表格答案。
- 验证层：**10/11 claims supported，1 unsupported（客户姓名与 customer_id 的映射不在订单记录中），guard.block=false**。

结论：**KG 工具 + 执行器 + 证据适配 + 答案生成 + 验证的“显式路由”全链路可用。**

### 8.3 自动路由缺口（真实限制）

自然语言问题“请沿着供应链实体关系，找出为 Gustavo Achong 供货的供应商”实际结果：

- 意图：`data_query`（规则快车道命中“客户/订单”类关键词）
- 路由：`sql`（不是 `kg`）
- 结果：Text-to-SQL 仍然答对了 5 家供应商，但走的是 SQL，不是图谱。

根因（均为现有代码结构限制，不是 mock 问题）：

1. `IntentResult` 只有 `data_query / knowledge_query / complex_analysis / clarification` 四类，没有“关系查询”意图。
2. `TaskRouterNode` 只有在规则快车道不命中时才走 LLM 轮廓分析；关系问题通常已被判成 `data_query`，因此没有机会设置 `requires_relationship_reasoning`。
3. `ExecutionStep` 模型没有 `template_id` / `parameters` 字段，路由层即使选出 `kg`，也无法把模板和参数传给执行器；`MultiToolExecutionNode._run_kg` 会诚实返回 `skipped_no_template`。

**因此：KG 目前是“工具可用、显式路由可用、自然语言自动路由不可用”。** 这是进入 Phase 1 前必须决定的事项：要么补齐 KG 查询规划，要么在 Phase 1 明确把自然语言 KG 排除在验收范围外。

---

## 9. RAG / SQL / 多源融合端到端

真实 HTTP 调用 `POST /api/chat`，结果如下：

| 场景 | 问题 | 路由 | 工具 | 状态 | 证据 | 验证 | 耗时 |
|---|---|---|---|---|---|---|---|
| SQL | 查询订单数量最多的前 5 个客户名称及订单数 | sql | sql ok | `verified` | 1 | 8 supported / 0 unsupported | 39.59s |
| RAG | 公司差旅报销政策里对住宿标准是怎么规定的 | rag | rag ok | `verified` | 5 | 6 supported / 0 unsupported | 68.77s |
| 多源 | 结合差旅制度说明住宿标准并统计 Top5 客户 | multi_tool | rag+sql+analysis 全 ok | `guarded` | 6 | 13 supported / 1 unsupported，guard.block=false | 47.84s |
| 关系问题 | 找出为 Gustavo Achong 供货的供应商 | sql | sql ok | `verified` | 1 | 7 supported / 0 unsupported | 63.46s |

代表性答案：

- RAG：正确引用《员工差旅与费用报销管理制度》，给出一线 600 / 二线 450 / 三线 350 的住宿标准，并说明超标需事前书面批准。
- 多源：同时给出 Top5 客户订单数与差旅住宿标准，SQL 与 RAG 两节分开引用来源。
- 关系问题：虽然走 SQL，仍正确返回 5 家供应商（Fitness Association、G & K Bicycle Corp. 等）。

结论：**RAG、SQL、多源融合均真实可用；多源偶发 1 条 unsupported 会被标注为 `guarded`，但不会拦截答案。**

---

## 10. SSE、`/health` 与 API 回归

### 10.1 `/health`

```json
{"status":"ok","llm":"ok","embedding":"ok (bge-m3)","milvus":"ok","database":"ok"}
```

### 10.2 SSE

`POST /api/chat/stream` 实测：

- 事件数：**11**
- 事件序列：`task_started → intent → routing → tool_started → tool_completed → answer → claim_extraction → evidence_collection → verification → guard → completed`
- 端到端耗时：**58.26s**
- 最终 payload：`status = verified`，`route = rag`
- 无断流、无 5xx。

### 10.3 其他 API

| API | 结果 |
|---|---|
| `GET /api/graph/entities` | 200，`id` 非空 |
| `GET /api/graph/entities?search=Gustavo` | 200，正确命中 |
| `GET /api/graph/relations?entity=Gustavo Achong` | 200，`target=Order #...` |
| `GET /api/knowledge/documents` | 200，27 篇文档 |
| `GET /api/analytics/summary` | 200 |
| `GET /api/evaluation/summary` | 200，`available=true` |

### 10.4 自动化回归

| 测试集 | 结果 |
|---|---|
| 单元测试 `pytest tests/unit` | **530 passed**（18.70s） |
| 真实集成测试（Milvus + BGE-M3 + Neo4j + 真实 LLM） | **15 passed**（62.71s） |
| Ruff（本轮改动文件） | **All checks passed** |
| 既有前端基线（本轮未改动前端） | `npm ci`、`vue-tsc -b`、Vitest 19 tests、ESLint 0、`vite build` 均通过 |

---

## 11. 本轮修复的真实缺陷与文件

| # | 缺陷 | 影响 | 修复 |
|---|---|---|---|
| 1 | 图谱关系只取 `b.name`，Order/Invoice 无 `name` | `target=null`，前端出现 null 节点 | 按节点标签选择业务键，Order→`order_id`、Invoice→`invoice_id` |
| 2 | 实体 `id` 只取 `node.id`，业务节点无该属性 | 前端实体 id 为空 | 使用标签业务键，element id 兜底 |
| 3 | Order 同时带 `customer_id`，属性顺序回退错误 | 订单显示成 `Customer #29484` | 标签业务键优先于属性顺序 |
| 4 | 结构化输出只接受纯 JSON；空响应直接失败 | 真实模型夹带文本时整条管线失败 | 提取首个 JSON 对象/数组；空/截断明确拒绝；`max_retries+1` 重试并递增 token 预算 |
| 5 | fake 后端 `phase4=True` 仍加载真实 Embedding | 单测尝试下载 HuggingFace 模型并挂起 | `backend="fake"` 使用确定性 `HashEmbedder` |
| 6 | KG 成功后被证据层当作记录列表的长度 | `TypeError: object of type 'int' has no len()`，阶段 4 崩溃 | 执行器同时暴露 `rows`（计数）与 `records`（记录列表）；证据层只接受列表 |
| 7 | 答案节点只读 SQL/RAG，不读 KG | 图谱查询成功却回答“没有证据” | 新增 `kg_result` 通道；答案提示词、渲染、fallback 均支持 KG |
| 8 | KG 证据正文只有“N record(s)” | 验证 LLM 看不到具体字段，KG 答案被误判为 unsupported | 证据正文嵌入有界 JSON 记录预览 |

修改文件：

```text
src/api/routes/graph.py
src/core/evidence_adapter.py
src/core/llm_client.py
src/core/state.py
src/graph/builder.py
src/nodes/answer_generation.py
src/nodes/evidence_collection.py
src/nodes/multi_tool_execution.py
tests/unit/test_phase6_api_routes.py
tests/unit/test_multi_tool_execution.py
tests/unit/test_evidence_collection_dedupe.py
```

新增回归测试 4 个：

- 图谱显示名/实体 id 的标签业务键优先。
- KG 执行器同时提升 `rows` 与 `records`。
- 证据层使用 `records` 而不是整数 `rows`。
- 旧格式仅有整数 `rows` 时不会崩溃。

---

## 12. 未验证项、阻塞与是否具备进入 Phase 1 条件

### 12.1 已具备

- 真实 LLM 连通、意图分类、结构化输出、Text-to-SQL。
- BGE-M3 真实维度/归一化/语义区分。
- Milvus 真实写入、schema、Dense 检索。
- Dense / BM25 / RRF / Reranker 全链路。
- Neo4j 真实图谱（12 万节点 / 30 万关系）、只读防护、图谱 API。
- RAG、SQL、多源融合、SSE、`/health`。
- KG 工具链（25 模板）与显式路由下的 KG 全链路。

### 12.2 尚不具备 / 未完成

1. **自然语言自动路由到 KG 未实现**：缺少关系意图、KG 查询规划、`template_id/parameters` 传递。当前关系问题落到 SQL；SQL 可能答对，但不是图谱路径。
2. **KG 自动模板选择未实现**：即使手工让路由选中 `kg`，执行器也需要显式 `template_id`，否则诚实失败 `skipped_no_template`。
3. **Docker Desktop 稳定性**：空闲时仍可能自行退出，已加看护脚本；这是外部环境风险，不是应用缺陷。
4. **验证层保守**：多源/KG 偶发 1 条 unsupported，会标记 `guarded`，但 guard 不拦截；未发现系统性误杀。

### 12.3 判定

**有条件具备进入 Phase 1 的条件（Conditional GO）。**

- 如果 Phase 1 的核心验收是 **LLM + Embedding + Milvus + RAG/SQL + 多源 + SSE + Neo4j 工具链**，当前已经通过。
- 如果 Phase 1 要求 **自然语言 KG 全链路**（自动选模板、自动路由、图谱答案），当前**不具备**；应把“KG 查询规划与自动路由”列为 Phase 1 的首个补齐项，或在 Phase 1 验收范围中明确排除 KG 自动路由。
- 本轮没有用 Mock 掩盖任何外部服务失败；所有真实失败、守卫拦截和路由缺口均已记录。

---

## 附：复现命令（凭据全部来自环境变量）

```powershell
# 后端（示例：显式覆盖 .env 中的 Embedding / Milvus / Neo4j 配置）
$env:EMBEDDING_MODEL="F:\mode\bge-m3-safetensors"
$env:MILVUS_HOST="47.120.58.250"; $env:MILVUS_PORT="19530"
$env:MILVUS_COLLECTION="eae_verify_kb"
$env:NEO4J_URI="bolt://127.0.0.1:7687"
python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000

# 知识库构建（隔离集合，不覆盖远端已有集合）
python scripts/build_kb.py --rebuild

# 回归
python -m pytest tests/unit -q
python -m pytest tests/integration/test_real_milvus_rag.py tests/integration/test_kg_tool.py tests/integration/test_neo4j_client.py -q
python -m ruff check src tests
```
