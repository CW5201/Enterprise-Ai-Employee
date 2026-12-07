# Phase 0.6 自然语言知识图谱自动路由交付报告

- 交付日期：2026-12-07
- 交付范围：在现有 Agent 上补齐「自然语言 → KG 模板规划 → 路由 → Neo4j → 证据 / 答案 / Guard / SSE」链路
- 明确不包含：Phase 1 及 PostgreSQL、MCP、Skill、Workflow、Approval、RBAC 等任何 2.0 新模块
- 基线提交：`3513c4c`（`fix: live integration defects (KG fusion, answers, graph labels, structured JSON)`）
- 工作分支：`main`
- 结论先行：**现有 25 个只读 KG 模板已经可以通过自然语言被安全、可审计地路由和执行；未生成任何 Cypher，未绕过只读防护。真实 Neo4j、真实 HTTP / SSE 链路已验证，但真实 LLM 与真实 Milvus 在本轮环境中不可用，相关车道只完成了离线 / 单测 / 评测覆盖，不能宣称已在线验收。**

---

## 1. 结论与验收摘要

### 1.1 已完成

| 能力 | 状态 | 证据 |
| --- | --- | --- |
| 新增 `relationship_query` 意图，保留原四类意图 | 完成 | `src/nodes/intent_understanding.py`；`tests/unit/test_intent_kg.py` |
| 自然语言 → 固定 KG 模板规划，不生成 Cypher | 完成 | `src/core/kg_planner.py`；`tests/unit/test_kg_planner.py` |
| 参数提取、类型、实体归属、防臆造校验 | 完成 | 规划器 `validate_plan`；Planner 单测 38 条 |
| 名称 → ID 的两步有界计划 | 完成 | `find_*_by_name → 关系模板`，`$from_step` 绑定 |
| 单 KG / SQL+KG / RAG+KG 路由 | 完成（RAG+KG 未接真实 Milvus） | `src/nodes/task_router.py`；`tests/unit/test_task_router_kg.py` |
| 低置信度回退 SQL / RAG，普通 `data_query` 不默认走 KG | 完成 | 路由回退单测与评测 |
| 复用现有 KG 执行器、Phase 4 证据、Answer Guard、SSE | 完成 | `multi_tool_execution.py`、`evidence_adapter.py`、`answer_generation.py` |
| 真实 Neo4j 集成与真实 SSE 端到端 | 完成 | `tests/integration/test_kg_router_real.py`，16 条真实集成通过 |
| 版本化评测集与可复现脚本 | 完成 | `data/eval/phase06_kg_tasks.jsonl`；`scripts/eval_phase06_kg.py` |
| 全量单元测试与静态检查 | 通过 | `615 passed`；Ruff 全通过 |

### 1.2 关键数字

- 版本化评测集：**30 条**，`phase0.6-v1`
- 意图（确定性规则车道）：**29/29 = 100.00%**（1 条按设计交给 LLM 车道，不计入）
- KG 规划：**27/28 = 96.43%**
- 路由：**29/29 = 100.00%**
- 模板覆盖：**13/24 = 54.17%**（规划器可见 24 个，`relationship_exists` 为动态 helper 不参与自然语言选择）
- 真实 Neo4j 集成：**16 passed**
- 全量单元测试：**615 passed**
- 静态检查：**Ruff All checks passed**

### 1.3 不能宣称通过的部分

1. **真实 LLM 未配置**：本轮 `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` 均为空。真实模型驱动的意图车道与 KG 规划兜底车道**没有在线验收**；评测只覆盖确定性规则车道。
2. **真实 Milvus / BGE 未在本轮重新验证**：KG 单工具链路不依赖 Milvus；RAG+KG 仅由单测与评测覆盖，未做真实向量库端到端。
3. **离线答案质量不能评价**：离线 LLM 下 `claim_extraction` 返回 `claims_empty`，Guard 为 `no_verification_ran`，答案文本是结构化 fallback，不代表自然语言答案质量。
4. **Docker Desktop 本轮多次自动退出**：失败均发生在容器停止期间，重跑前已确认 `eae-neo4j` 为 `healthy`，最终测试结果有效。

### 1.4 是否可进入 Phase 1

- **工程链路与安全边界**：具备进入 Phase 1 的条件。
- **真实 LLM / 真实 Milvus 集成项**：不具备，应作为 Phase 1 的前置或首批任务补齐后重新验收。
- 建议：Phase 1 开始前先补一次「真实 LLM + 真实 Milvus + 真实 Neo4j」三方同时在线的验收，并把结果追加到本报告。

---

## 2. 范围、约束与不做的事

### 2.1 范围

只完善现有 Agent 的 KG 自动路由能力，具体包括：

1. 识别实体关系、订单 / 客户 / 产品 / 供应商关联、多跳关系类问题；
2. 把关系问题映射到现有只读模板；
3. 提取并严格校验模板参数；
4. 让路由器支持 KG 单工具、SQL+KG、RAG+KG；
5. 复用已有执行、证据、答案、Guard、SSE、Trace；
6. 补齐测试、评测与交付报告。

### 2.2 硬约束（全部遵守）

| 约束 | 落实方式 |
| --- | --- |
| 不允许模型生成任意 Cypher | 规划器只输出 `template_id` + `parameters`；Cypher 只存在于 `KGTool` 固定模板 |
| 不绕过只读防护 | 执行始终走 `KGTool.run`；动态 helper 只走 `query_relation_exists` 的白名单校验 |
| 不修改模板业务含义 | `src/tools/kg_tool.py` 未改动 |
| 不破坏旧 SQL / RAG / Analysis 计划 | `ExecutionStep` 只新增可选字段；旧计划缺省为空 |
| 不删除已有测试 | 旧测试全部保留并通过 |
| 不变更 API URL / 响应字段 / SSE 事件语义 | 仅新增数据内容，不新增/改名字段 |
| 不升级无关依赖 | 未改依赖清单 |
| 不做无关重构 | 改动集中在意图、路由、执行、证据四层 |

### 2.3 明确不做

- 不新增模板，不实现任意图查询 DSL；
- 不实现 Phase 1 的会话记忆、任务编排或新存储；
- 不实现 2.0 的 PostgreSQL、MCP、Skill、Workflow、Approval、RBAC；
- 不为覆盖缺口伪造反向关系模板。

---

## 3. 基线与环境

### 3.1 代码基线

- 分支：`main`
- 基线 HEAD：`3513c4c`
- 本轮改动：9 个既有文件修改，11 个新文件（含本报告）
- 既有代码修改量：`618 insertions(+), 30 deletions(-)`（`git diff --stat`，不含新增文件）

### 3.2 运行环境

| 组件 | 实际状态 |
| --- | --- |
| Python | 3.11 |
| FastAPI / LangGraph | 现有版本，未升级 |
| DuckDB | 正常（`/health` database `ok`） |
| Neo4j | 容器 `eae-neo4j`，`neo4j:5.26-community`，`bolt://127.0.0.1:7687`，最终验证时 `healthy` |
| 图数据 | WWI 真实图；本轮使用 customer `29484`、order `43665` / `50756`、invoice `44127`、supplier `1492`、item `437`、customer name `Gustavo Achong` |
| Embedding | 本地 `F:\mode\bge-m3-safetensors`，`HF_HUB_OFFLINE=1` |
| LLM | **离线**（无 endpoint / key） |
| Milvus | **离线** |
| RAG 后端（live 验收） | `EAE_RAG_BACKEND=fake`，避免依赖 Milvus |

### 3.3 环境注意事项

- Docker Desktop 在 Windows 上本轮多次自行退出。任何「凭据为空」「连接 7687 被拒绝」的失败都先检查 `docker ps` / 容器健康，再重跑。
- Neo4j 凭据从 `docker inspect eae-neo4j` 注入环境变量，**未打印、未写入仓库、未写进报告**。
- 后端启动时必须覆盖 `EMBEDDING_MODEL=F:\mode\bge-m3-safetensors` 并设置 `HF_HUB_OFFLINE=1`，否则 `.env` 中的 `text-embedding-v4` 会触发 HuggingFace 下载并导致启动阻塞。

---

## 4. 审计：改造前的关键缺口

改造前，系统已有 25 个只读 KG 模板和可执行的 `KGTool`，但自然语言无法稳定到达它们：

1. **意图层缺少关系类**：只有 `data_query` / `knowledge_query` / `complex_analysis` / `clarification`。关系问题要么被误判为 SQL，要么落到 LLM 车道。
2. **路由器没有 KG 能力映射**：关系意图无法形成 KG 候选，KG 不会进入 `execution_plan`。
3. **执行计划缺少 KG 字段**：`ExecutionStep` 只有 `tool` / `purpose` / `depends_on`，无法携带模板和参数。
4. **多工具执行器无法运行 KG**：即使计划里出现 `kg`，也没有模板注入、参数绑定和结果封装。
5. **纯 KG 运行没有证据**：Phase 4 的 `evidence_v4` 已能适配 KG，但旧 `evidence` 通道为空，导致 `/api/chat` 与 SSE `completed` 的证据面板为空。
6. **模板覆盖存在天然缺口**：`Order → Customer`（反向 `PLACED`）与 `Supplier → Product`（反向 `SUPPLIED_BY`）没有只读模板。

本轮逐项补齐，并对第 6 项采取「显式不支持」而不是伪造。

---

## 5. 设计总览

### 5.1 目标链路

```text
用户问题
  │
  ▼
Intent Understanding
  ├─ 规则快车道：高精度关系问法 → relationship_query
  └─ LLM 车道：结构化 IntentResult（低置信度仍可回退 SQL/RAG）
  │
  ▼
Task Router
  ├─ 关系能力增强（requires_relationship_reasoning）
  ├─ 生成候选工具（kg / sql / rag / analysis）
  └─ KG Planner：选模板 + 提取/校验参数
  │
  ▼
RoutingDecision.execution_plan
  └─ ExecutionStep(tool="kg", template_id=..., parameters=...)
  │
  ▼
Multi-Tool Execution
  ├─ $from_step 绑定解析
  ├─ KGTool.run（固定只读模板）
  └─ tool_results + legacy evidence
  │
  ▼
Evidence Collection → Verification → Answer → Answer Guard → SSE
```

### 5.2 设计原则

1. **模板优先，Cypher 禁止**：模型只能选目录中的 `template_id`，不能写查询语句。
2. **双车道，规则兜底**：确定性高精度规则保证常见问题可复现、可离线测试；结构化 LLM 兜底覆盖规则未命中的说法。
3. **拒绝优于猜测**：缺参、非法模板、类型错误、问题中未出现的 ID 一律拒绝执行。
4. **失败诚实降级**：多工具可丢弃 KG 保留其他工具；纯 KG 失败明确 clarification / unsupported；不静默换模板。
5. **复用而非重写**：执行、证据、答案、Guard、SSE 全部复用现有实现。

---

## 6. 意图识别：新增 `relationship_query`

### 6.1 词表与兼容

- 新增第五类意图 `relationship_query`，原 `data_query` / `knowledge_query` / `complex_analysis` / `clarification` 保持不变。
- 旧调用方、旧测试、旧路由分支无需修改。

### 6.2 规则快车道

只匹配「实体遍历」而不是「实体提及」。典型正例包括：

- 「客户 ID 29484 下过哪些订单？」
- 「客户 ID 29484 的订单发货了哪些库存商品？」
- 「客户 ID 29484 属于哪个客户类别？」
- 「哪些客户购买过供应商 ID 1 供应的商品？」
- 「供应商 ID 1 的送货城市在哪里？」
- 「发票 44127 上的商品分别由哪些供应商提供？」
- 「客户 ID 29484 与订单的关联路径」
- 「请用图谱核对客户 29484 的订单」

以下负例必须留在原车道：

- 「统计客户订单数量」→ `data_query`
- 「统计最近三个月销售额」→ `data_query`
- 「供应链预警制度」→ `knowledge_query`
- 「供应商 ID 1 的完整名称」→ `data_query`（实体名称查询，不是关系遍历）

> 说明：ID 名称查询规则被刻意收窄为「实体 + ID + 的 + 名称/信息 + 是什么/是多少/叫什么」。否则「供应商 ID 1 的完整名称」会被误判为关系问题。该收窄有专门负例测试。

### 6.3 实体提取

- 识别 `客户 / 供应商 / 订单 / 发票 / 库存商品 / 商品 / 产品` 后紧跟的数字 ID，写入 `entities`，例如 `id:客户:29484`。
- 实体类型在 KG 规划阶段再次从原始问题提取并校验，不信任上游的误解析。

### 6.4 LLM 车道与离线兼容

- LLM 提示已扩展 `relationship_query`，并要求结构化输出。
- 离线后端 `src/core/llm_client.py` 增加关系问法启发式，保证无模型时旧测试与本地演示仍可运行。
- 低置信度关系意图仍允许回退 SQL/RAG，不强制 KG。

---

## 7. KG 模板规划与参数校验

### 7.1 模板目录

- 现有模板：**25 个**。
- 规划器可见：**24 个**。
- 排除：`relationship_exists`。它是动态 helper，需要调用时显式给出图标签，不能从自然语言安全选择；它仍保留原显式 API，不参与自然语言规划。

规划器不复制模板定义，直接读取 `KGTool.list_templates()`，因此模板目录始终以 `src/tools/kg_tool.py` 为唯一权威来源。

### 7.2 确定性快车道

高精度规则按「最具体优先」排序，覆盖：

| 问题方向 | 模板 |
| --- | --- |
| 客户 → 订单 | `customer_orders` |
| 客户 → 订单 → 商品 | `customer_order_item_paths` |
| 客户 → 客户类别 | `customer_buying_group` |
| 客户 → 订单 → 发票 | `customer_invoices` |
| 客户 → 商品 → 供应商 | `customer_item_suppliers` |
| 客户 + 供应商 → 商品 | `customer_items_via_supplier` |
| 客户订单数量 | `count_orders_by_customer` |
| 订单 → 商品 | `order_items` |
| 订单 → 发票 | `order_invoices` |
| 发票 → 商品 | `invoice_lines` |
| 发票 → 商品 → 供应商 | `invoice_item_suppliers` |
| 商品 → 供应商 | `item_suppliers` |
| 供应商 → 送货城市 | `supplier_city` |
| 供应商 → 客户 | `supplier_customers` |
| 实体 ID 名称 / 详情 | `customer_by_id` / `supplier_by_id` / `item_by_id` / `order_by_id` / `invoice_by_id` |

### 7.3 LLM 结构化兜底

- 输入：模板目录 + 用户问题。
- 输出：`KGPlanProposal { steps[], confidence, reason }`，Pydantic 校验。
- 模型输出只是「提案」，必须再次通过同一套 `validate_plan`；非法提案被拒绝，不会执行。
- 模型失败 / 输出畸形 / 空 steps → `no_match`，不猜测。

### 7.4 参数校验矩阵

| 校验 | 错误码 | 行为 |
| --- | --- | --- |
| 模板不存在 / 不可选 | `unknown_template` | 拒绝 |
| 缺少必需参数 | `missing_parameter` | 拒绝 |
| 多传参数 | `unknown_parameter` | 拒绝 |
| ID 不是正整数 | `invalid_parameter_type` | 拒绝 |
| 问题中完全没有该类型 ID | `fabricated_id` | 拒绝 |
| ID 与实体类型不匹配 | `parameter_entity_mismatch` | 拒绝 |
| 名称不在问题中 | `fabricated_name` | 拒绝 |
| 依赖不是更早步骤 | `invalid_dependency` | 拒绝 |
| `$from_step` 指向未来 / 非 `find_*_by_name` | `invalid_binding` | 拒绝 |
| 计划超过两步 | `too_many_steps` | 拒绝 |

### 7.5 名称 → ID 两步计划

当问题只给名称、不给 ID 时：

```text
step 1: find_customer_by_name  {name: "Gustavo Achong"}
step 2: customer_orders        {customer_id: {$from_step: 1, field: "customer_id"}}
        depends_on: [1]
```

- 只允许绑定到更早的 `find_*_by_name` 步骤；
- 执行器从上游 records 中收集字段值；
- 必须恰好得到一个不同值，否则拒绝（`ambiguous` / `no upstream value`）；
- 不生成任何 Cypher。

### 7.6 显式覆盖缺口

以下方向明确归类为 `unsupported_relationship`，不选任何模板：

- `Order → Customer`（反向 `PLACED`）；
- `Supplier → Product`（反向 `SUPPLIED_BY`）。

真实集成测试对这两个方向都有专门用例，断言「拒绝 / 不伪造」。

---

## 8. 路由：单 KG / SQL+KG / RAG+KG / 回退

### 8.1 能力增强

- `relationship_query`：强制 `requires_relationship_reasoning=True`。
- `complex_analysis`：仅当检测到真实关系信号时才追加 KG 能力，原有 SQL+RAG 分析不受影响。
- 关系问题若同时含知识词 / 强分析词，分别形成 `RAG+KG` / `SQL+KG`。
- 普通 `data_query` 不会因为出现「客户 / 订单 / 供应商」等词就默认走 KG。

### 8.2 路由决策

| 场景 | 结果 |
| --- | --- |
| 纯关系问题，模板规划成功 | `route=kg`，`tools=["kg"]` |
| 关系 + 结构化统计 | `route=multi_tool`，`tools=["sql","kg"]` |
| 关系 + 政策 / 制度知识 | `route=multi_tool`，`tools=["rag","kg"]` |
| 多工具但 KG 规划失败 | 丢弃 KG，保留 SQL/RAG/Analysis |
| 低置信度关系意图且无模板 | 回退现有 SQL/RAG 能力路径 |
| 高置信度纯 KG 且无模板 | `clarification` / unsupported |
| 普通 `data_query` | 保持原 SQL 行为 |
| 普通 `knowledge_query` | 保持原 RAG 行为 |

### 8.3 执行计划注入

- `_apply_kg_plan` 把计划中的单个 `kg` 步骤替换为 1～2 个真实 KG 步骤；
- 后续步骤重新编号，`depends_on` 重映射到替换后的最后一步；
- `RoutingDecision` 仍通过严格 Pydantic 校验（plan 中 tool 必须在 `tools` 中）；
- `_remove_kg` 在失败时重排并保留其他工具依赖，避免悬空引用。

### 8.4 Trace

`routing_trace["kg_plans"]` 记录：

- `intent` / `intent_confidence`
- `status`（`applied` / `degraded` / `fallback` / `no_template` / `unsupported`）
- `source`（`rule` / `llm`）
- `reason` / `error_code`
- `plan`（步骤、模板、参数、依赖）

因此每次 KG 路由都能回答「为什么选它 / 为什么没选它」。

---

## 9. 执行、证据、答案、Guard、SSE

### 9.1 执行计划兼容

`ExecutionStep` 新增两个**可选**字段：

```python
template_id: str = ""
parameters: dict[str, Any] = Field(default_factory=dict)
```

旧 SQL / RAG / Analysis 步骤不填即可，序列化与校验不受影响。

### 9.2 `$from_step` 解析

- 只能引用更早步骤；
- 上游必须成功；
- 从 records 中递归收集指定字段；
- 结果必须唯一；
- 失败返回 `unresolved_binding`，该步骤失败，不伪造参数。

### 9.3 工具生命周期

- 调用方注入的 `KGTool` 不被执行器关闭；
- 执行器自建的 `KGTool` 在 `finally` 中关闭；
- 动态 `relationship_exists` 只通过 `query_relation_exists` 的显式白名单调用。

### 9.4 证据

- Phase 4 `evidence_v4` 继续由 `evidence_adapter.adapt_kg` 生成，provenance 包含 `template_id` 与 `resolved_parameters`。
- 新增 legacy `EvidenceItem(source_type="kg", source_ref="kg:{template}")`，让 `/api/chat`、SSE `completed`、报告读取到 KG 证据。
- 两路证据通过相同 `source_ref` 去重，不会重复。
- 客户端证据只暴露安全标量投影（模板 ID、查询类型、行数）；完整参数保留在 `routing_trace` / `evidence_v4`。

### 9.5 答案

- 答案节点识别 `tool_results` 中的 KG 记录；
- 渲染模板 ID、参数、记录数与记录预览；
- 明确标注「来源 Neo4j」；
- 不把 KG 文本伪装成 SQL 或 RAG 结论。

### 9.6 Guard 与 SSE

- Guard 语义未改；离线无 claims 时仍返回 `no_verification_ran`，不误判通过。
- SSE 事件类型与顺序未改：

```text
task_started
→ step(intent)
→ routing
→ tool_started
→ tool_completed
→ answer
→ verification(claim_extraction)
→ verification(evidence_collection)
→ verification
→ guard
→ completed
```

- `completed.payload.evidence` 现在包含 `kg`；SQL+KG 场景同时包含 `duckdb` 与 `kg`。

---

## 10. 测试：单元 + 真实 Neo4j + SSE 端到端

### 10.1 新增测试

| 文件 | 用例数 | 覆盖 |
| --- | ---: | --- |
| `tests/unit/test_kg_planner.py` | 37 | 目录、规则规划、两步绑定、全部参数校验、LLM 兜底、拒绝伪造 |
| `tests/unit/test_intent_kg.py` | 28 | 五类意图兼容、关系正负例、实体提取、规则车道不调 LLM |
| `tests/unit/test_task_router_kg.py` | 14 | 单 KG、SQL+KG、RAG+KG、失败回退、非 KG 回归 |
| `tests/unit/test_multi_tool_kg_binding.py` | 6 | `$from_step` 成功 / 歧义 / 上游失败、Trace、工具生命周期 |
| `tests/integration/test_kg_router_real.py` | 6 | 真实 Neo4j 四方向、证据链路、真实 HTTP + SSE |
| 合计 | **91** | 新增文件中 85 条单测 + 6 条真实集成 |

### 10.2 真实 Neo4j 集成

运行条件：`NEO4J_INTEGRATION=1` + 真实凭据；实体 ID 从图中动态发现，不硬编码。

覆盖：

1. 客户 → 订单：模板存在，执行成功；
2. 订单 → 商品：模板存在，执行成功；
3. 客户 → 订单 → 证据 → 答案：证据进入 Phase 4 与答案；
4. 真实 `/api/chat/stream`：路由 → 工具 → `evidence_v4` → completed KG 证据 → latency；
5. 订单 → 客户：无模板，显式覆盖缺口；
6. 供应商 → 产品：无模板，显式覆盖缺口。

结果：

```text
tests/integration/test_kg_router_real.py
tests/integration/test_kg_tool.py
tests/integration/test_neo4j_client.py
=> 16 passed
```

### 10.3 SSE 端到端断言

`test_customer_orders_stream_over_sse` 使用真实 FastAPI `TestClient` + 真实 Neo4j：

- HTTP 200，`content-type` 为 `text/event-stream`；
- `routing.payload.route == "kg"`；
- `routing_trace.kg_plans[0].plan[0].template_id == "customer_orders"`；
- 参数等于动态发现的 `customer_id`；
- `tool_completed` 中 KG 调用 `ok=True`；
- `evidence_v4` 含 `source_type="kg"` 且 provenance 含模板与解析参数；
- `completed.payload.evidence` 含 `kg`；
- `completed.payload.latency.total_ms` 存在；
- 无 `error` 事件。

### 10.4 全量回归与静态检查

```text
python -m pytest tests/unit -q
=> 615 passed

python -m ruff check src tests scripts/eval_phase06_kg.py
=> All checks passed
```

---

## 11. 版本化评测

### 11.1 数据集

- 路径：`data/eval/phase06_kg_tasks.jsonl`
- 元信息：`data/eval/phase06_kg_tasks.meta.json`
- 版本：`phase0.6-v1`
- 样本：**30 条**
- 分类：

| 分类 | 数量 |
| --- | ---: |
| 计划应成功（planned KG） | 18 |
| 覆盖缺口 | 2 |
| SQL 对照 | 3 |
| RAG 对照 | 2 |
| 组合（SQL+KG / RAG+KG） | 3 |
| 模糊输入 | 2 |
| 拒绝 / 不支持 | 2 |

- 真实 ID 来源：live Neo4j（customer `29484`、order `43665` / `50756`、invoice `44127`、supplier `1492`、item `437`、customer name `Gustavo Achong`）。
- 每条样本带 `dataset_version`，结果可复现。

### 11.2 指标

| 指标 | 结果 |
| --- | --- |
| 意图（规则车道） | **29/29 = 100.00%** |
| 意图交 LLM 车道 | 1 条（不计入准确率） |
| KG 规划 | **27/28 = 96.43%** |
| 规划状态分布 | `planned=19`、`rejected=5`、`no_match=4` |
| 路由 | **29/29 = 100.00%** |
| 路由跳过 | 1 条 |
| 模板覆盖 | **13/24 = 54.17%** |
| 规划器目录 | 25 个模板，规划器可见 24，排除 `relationship_exists` |

### 11.3 模板选择分布

| 模板 | 次数 |
| --- | ---: |
| `customer_orders` | 6 |
| `customer_buying_group` | 2 |
| `find_customer_by_name` | 2 |
| `supplier_customers` | 2 |
| `customer_by_id` | 1 |
| `customer_invoices` | 1 |
| `customer_order_item_paths` | 1 |
| `invoice_item_suppliers` | 1 |
| `invoice_lines` | 1 |
| `item_suppliers` | 1 |
| `order_invoices` | 1 |
| `order_items` | 1 |
| `supplier_city` | 1 |

### 11.4 唯一失败与解释

```text
p06-018 [plan] 统计客户订单数量
expected: no_match
actual:   rejected / missing_parameter
reason:   template 'count_orders_by_customer' requires ['customer_id']
```

解释：

- 该问题没有给出客户 ID，规划器识别出「客户订单数量」方向，但缺少必需参数，因此**安全拒绝**，没有执行任何查询；
- 数据集期望把它归类为 `no_match`，属于「口径差异」，不是危险行为；
- 评估脚本保留该失败，不做样本删除或结果美化。

### 11.5 未选中模板

```text
count_orders_by_customer, customer_item_suppliers,
customer_items_via_supplier, customer_items_via_supplier_both,
find_item_by_name, find_supplier_by_name, group_member_count,
invoice_by_id, item_by_id, order_by_id, supplier_by_id
```

解释：

- 覆盖率的分母是规划器可见的 24 个模板，分子是评测集实际选中的不同模板；
- 覆盖率 54.17% 反映的是「**当前数据集覆盖面**」，不是规划器只能支持 13 个模板；
- `find_*_by_name` 只有部分在名称样本中被选中；ID 直查模板在评测集中样本较少；
- 未为了刷覆盖率而添加样本，后续可扩充数据集再报告。

### 11.6 指标边界

- 只评估确定性规则车道；真实 LLM 车道未在线评估。
- 路由评估使用固定意图与置信度驱动路由器，不经过真实意图节点。
- 因此以上数字不能外推为「任意自然语言问法的线上准确率」。

---

## 12. 真实运行验证与限制

### 12.1 `/api/chat` 实测

后端：`EAE_RAG_BACKEND=fake`、本地 BGE-M3、真实 Neo4j、离线 LLM。

| 问题 | HTTP | 路由 | 结果 |
| --- | ---: | --- | --- |
| 客户 ID 29484 下过哪些订单？ | 200 | `kg` | `customer_orders`，7 条订单 |
| 订单 43665 包含哪些产品？ | 200 | `kg` | `order_items`，10 条商品 |
| 发票 44127 上的商品分别由哪些供应商提供？ | 200 | `kg` | `invoice_item_suppliers`，3 条供应商 |

三条响应均：

- `intent = relationship_query`
- `evidence` 含 1 条 `source_type="kg"` 证据
- 证据含 `template_id`、`query_type`、`row_count`
- 未泄露原始行数据

### 12.2 `/api/chat/stream` 实测

| 问题 | 路由 | 工具 | 事件序列 | completed 证据 |
| --- | --- | --- | --- | --- |
| 客户 ID 29484 下过哪些订单？ | `kg` | `["kg"]` | 完整 11 个事件 | 1 条 `kg` |
| 客户 ID 29484 下过哪些订单？并统计这些订单的数量 | `multi_tool` | `["sql","kg"]` | 完整 11 个事件 | `duckdb` + `kg` |

事件序列：

```text
task_started → step(intent) → routing → tool_started → tool_completed
→ answer → verification(claim_extraction) → verification(evidence_collection)
→ verification → guard → completed
```

修复前 KG-only 运行的 `completed.evidence` 为空；本轮已确认非空。

### 12.3 限制（必须如实记录）

1. **LLM 离线**：真实意图 LLM 车道、KG 规划 LLM 兜底车道未在线验收；离线启发式只保证可运行，不代表模型效果。
2. **claims 为空**：`claim_extraction` 需要结构化 LLM 输出；离线环境返回 `claims_empty`，Guard 为 `no_verification_ran`，`supported_claims=0`。
3. **答案质量未验收**：当前答案是结构化 fallback（列出模板、参数、记录），不是自然语言总结，不能宣称答案质量通过。
4. **Milvus 离线**：`RAG+KG` 只有单测与评测覆盖；真实向量检索 + KG 融合未在本轮验收。
5. **Docker 不稳定**：多次 daemon 退出导致中途失败；最终结果均在容器 `healthy` 后重跑取得。
6. **证据投影**：客户端只看到 KG 安全标量；完整参数在服务端 trace 与 `evidence_v4`，这是有意的披露策略，不是丢数据。

---

## 13. 交付清单与 Phase 1 准入

### 13.1 修改文件

| 文件 | 作用 |
| --- | --- |
| `src/core/routing_types.py` | `ExecutionStep` 可选 `template_id` / `parameters` |
| `src/core/state.py` | 意图 / 路由注释更新 |
| `src/core/llm_client.py` | 离线 LLM 关系意图启发式 |
| `src/core/evidence_adapter.py` | KG 模板参数进入证据 provenance / content |
| `src/nodes/intent_understanding.py` | `relationship_query`、关系正则、实体 ID 提取 |
| `src/nodes/task_router.py` | KG 规划注入、组合路由、失败回退、Trace |
| `src/nodes/multi_tool_execution.py` | `$from_step` 绑定、KG 参数轨迹、legacy KG 证据、生命周期 |
| `src/nodes/evidence_collection.py` | KG 参数透传 |
| `src/nodes/answer_generation.py` | KG 模板参数渲染 |

### 13.2 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/core/kg_planner.py` | 模板规划、参数校验、两步计划、覆盖缺口 |
| `tests/unit/test_kg_planner.py` | 规划器单测 37 条 |
| `tests/unit/test_intent_kg.py` | 意图单测 28 条 |
| `tests/unit/test_task_router_kg.py` | 路由单测 14 条 |
| `tests/unit/test_multi_tool_kg_binding.py` | 绑定 / 生命周期单测 6 条 |
| `tests/integration/test_kg_router_real.py` | 真实 Neo4j + SSE 集成 6 条 |
| `data/eval/phase06_kg_tasks.jsonl` | 30 条版本化评测集 |
| `data/eval/phase06_kg_tasks.meta.json` | 数据集元信息 |
| `scripts/eval_phase06_kg.py` | 评测脚本 |
| `docs/upgrade/phase06_eval_results.json` | 最新机器可读评测结果 |
| `docs/upgrade/PHASE0_6_REPORT.md` | 本报告 |

### 13.3 可复现命令

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
python -m pytest tests/unit/test_kg_planner.py tests/unit/test_intent_kg.py `
  tests/unit/test_task_router_kg.py tests/unit/test_multi_tool_kg_binding.py -q
python -m ruff check src tests scripts/eval_phase06_kg.py
python scripts/eval_phase06_kg.py --output docs/upgrade/phase06_eval_results.json
```

真实 Neo4j：

```powershell
$env:NEO4J_INTEGRATION='1'
$env:NEO4J_URI='bolt://127.0.0.1:7687'
# 从容器环境注入 NEO4J_USER / NEO4J_PASSWORD（不要打印密码）
python -m pytest tests/integration/test_kg_router_real.py `
  tests/integration/test_kg_tool.py tests/integration/test_neo4j_client.py -q
```

### 13.4 Phase 1 准入判断

| 维度 | 判断 |
| --- | --- |
| 现有 Agent 未被破坏 | 通过（615 单测 + 旧集成） |
| KG 自动路由安全边界 | 通过（无 Cypher、无臆造、拒绝可审计） |
| 真实 Neo4j 执行 | 通过（16 集成） |
| 真实 HTTP / SSE 证据链路 | 通过（KG 与 SQL+KG） |
| 真实 LLM 意图 / 规划 | **未验证** |
| 真实 Milvus RAG+KG | **未验证** |
| 答案自然语言质量 | **未验证**（离线） |

**结论：可以进入 Phase 1 的工程开发，但真实 LLM / Milvus / 答案质量三项必须作为 Phase 1 的前置验收项重新跑通；在补齐前，不得对外宣称「完整 AI 数字员工已在线验收」。**

### 13.5 交付纪律

- 本报告与上述代码、测试、评测数据在同一提交中交付；
- 提交后确认 Git 工作区干净；
- 提交 Hash 由交付消息给出；
- 交付后停止，等待确认，不擅自进入 Phase 1。
