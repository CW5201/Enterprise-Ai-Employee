# Phase 5.1 Model Gateway 核心交付报告

- 交付日期：2026-12-11
- 交付范围：`src/core/model_gateway.py`、`LLMClient` 委托、模型目录 / 路由 / fallback / 预算 / 用量账本、配置与单测
- 明确不包含：`model_calls` / `tool_invocations` / `task_events` 持久化、Trace API、前端瀑布图与成本卡片（5.2 / 5.3）
- 基线提交：`4022a54`（`feat: Phase 4.3 task center, workflow designer and SSE stream`）
- 工作分支：`main`
- 结论先行：**在不改变 `LLMClient` 对外接口的前提下，引入可选的 Model Gateway：支持多模型目录、按 task/node 路由、有序 fallback、单次 token 预算与任务成本预算，并记录每次调用的 token、延迟与成本。默认关闭，既有单后端行为、API 与测试不受影响。**

---

## 1. 阶段目标与范围

### 1.1 来源

`docs/upgrade/AUDIT_AND_PLAN.md` Phase 5 要求：

> `ModelGateway`：多 provider/model、按 task/node 路由、超时/重试、
> fallback、token 预算、成本。
> `LLMClient` 保持旧接口，内部委托 Gateway；现有节点不改调用方式。
> 验收：主模型失败自动 fallback；预算超限拒绝或降级有明确错误；
> 每次 LLM 调用记录 token/成本。

Phase 5 体量较大，按既有做法拆为：

- **5.1** 网关核心（本报告）
- 5.2 调用 / 工具 / 事件持久化 + Trace API + 成本聚合
- 5.3 前端 Trace 瀑布图、token/成本卡片

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 模型目录 | `ModelSpec`：provider、endpoint、model、超时、重试、单价、上下文窗口 |
| 路由 | 按 node / task / 显式 model 选择模型链 |
| Fallback | 有序链，主模型失败自动切下一个 |
| 预算 | 单次 token 上限（可降级）、任务成本上限（超限明确报错） |
| 用量 | `UsageLedger`：token、成本、延迟、尝试次数、fallback 来源 |
| 客户端 | `LLMClient` 旧签名不变，可选委托 Gateway |
| Provider | OpenAI-compatible HTTP + 离线 provider |
| 配置 | `llm.gateway_enabled` / `llm.models` / `llm.routes` / `llm.budget` |
| 测试 | 19 条网关 / 客户端单测 |

### 1.3 本阶段明确不做

- 不持久化模型调用记录（5.2）。
- 不新增 Trace API 或前端页面（5.2 / 5.3）。
- 不修改现有节点调用方式，不替换 LangGraph。
- 不接入新供应商 SDK；仅保留 OpenAI-compatible HTTP。
- 不改变默认部署行为：网关默认关闭。

---

## 2. 设计选择

### 2.1 网关在 `LLMClient` 之下，而不是之上

现有节点统一持有 `LLMClient` 并调用 `generate` / `generate_structured`。若把网关做成新入口，所有节点都要改；因此把网关放在 `LLMClient` **内部**：

```text
Node -> LLMClient.generate(...) -> [gateway?] -> provider -> model endpoint
                                 -> [legacy backend] -> Qwen / offline
```

`LLMClient` 的公开签名保持不变，仅新增可选关键字参数：

```python
generate(system, user, *, task=None, node=None, model=None)
generate_structured(system, user, model_cls, *, task=None, node=None, model_name=None)
```

既有位置参数调用完全不受影响。

### 2.2 默认关闭，避免改变既有部署

`LLM_GATEWAY_ENABLED` 默认 `false`。关闭时 `LLMClient` 仍走 Phase 1 的单后端路径：

- `backend` 显式注入 -> 使用注入后端；
- `LLM_BASE_URL` 存在 -> `_QwenOpenAIBackend`；
- 否则 -> `_OfflineBackend`。

只有 `LLM_GATEWAY_ENABLED=1` 或显式传入 `gateway=` 才启用网关。

### 2.3 路由优先级

`resolve_route(task, node, model)` 的查找顺序：

1. 显式 `model`（绕过路由表）；
2. `node` / `node:<name>`；
3. `task` / `task:<name>`；
4. `default`；
5. 目录中第一个启用的模型。

路由值可以是单个模型名或有序列表；列表即 fallback 链。

### 2.4 Fallback 的边界

- 每个模型按 `max_retries + 1` 次尝试；HTTP 层的重试/退避由 provider 负责。
- 结构化输出的 JSON / Pydantic 校验失败在网关层重试。
- 任一模型耗尽后切下一个；全部失败抛出 `LLMError`，`details.chain` 记录尝试过的模型顺序。
- **预算错误不 fallback**：`BudgetExceededError` 直接抛出，因为换模型只会重复消耗同一预算。

### 2.5 预算语义

`BudgetPolicy`：

| 字段 | 语义 |
| --- | --- |
| `max_tokens_per_call` | 单次调用的总 token 上限；按 prompt 估算后**压缩输出预算**（降级） |
| `max_cost_usd_per_task` | 单任务累计成本上限；调用前按 prompt 估算 + 输出预算预估，超限直接拒绝 |

`0` 表示不限制。预算错误是 `LLMError` 子类，`code = "budget_exceeded"`，`retryable=False`，`details` 带模型、估算 token 或已花费/预估成本。

### 2.6 用量账本

`UsageLedger` 是进程内、线程安全的记录器：

- 每次调用记录：task、model、provider、prompt/completion/total tokens、cost、latency、attempts、fallback_from、offline、estimated_tokens、时间；
- `task_totals(task)` 与 `totals()` 返回 calls / token / cost 聚合；
- `snapshot()` 返回可序列化列表，便于 5.2 持久化与 API 输出。

本阶段不做跨进程持久化；重启后账本清空，这是 5.2 的范围。

### 2.7 Token 估算

Provider 返回 `usage` 时使用真实值；未返回时按“约 4 字符 / token”估算，并在 `Usage.estimated_tokens=True` 标记，避免把估算值伪装成计费值。

---

## 3. 核心类型与执行流程

### 3.1 核心类型

| 类型 | 作用 |
| --- | --- |
| `ModelSpec` | 单个模型端点的不可变配置 |
| `BudgetPolicy` | token / 成本预算 |
| `Usage` | 一次调用的用量、成本、延迟、fallback 来源 |
| `ProviderResult` | provider 返回的文本与 token |
| `GatewayResult` | 文本（或结构化值）+ `Usage` |
| `UsageLedger` | 线程安全用量账本与聚合 |
| `ModelProvider` | provider 协议 |
| `OpenAICompatibleProvider` | OpenAI-compatible HTTP，含重试/退避/usage 解析 |
| `OfflineProvider` | 复用 `_OfflineBackend` 的离线模型 |
| `ModelGateway` | 路由、fallback、预算、记录、返回 |

### 3.2 一次调用的执行流程

```text
LLMClient.generate(system, user, task=..., node=...)
  -> ModelGateway.resolve_route(...) -> [spec_1, spec_2, ...]
  -> for spec in chain:
       for attempt in 1..(max_retries + 1):
         - 预算检查 / 输出 token 降级
         - provider.complete / complete_structured
         - 成功: 计算成本, 写入 UsageLedger, 返回 GatewayResult
         - 失败: 记录日志, 可重试则继续, 否则切下一个模型
  -> 全部失败: raise LLMError(details={"chain": [...]})
```

结构化调用在网关层对 JSON / Pydantic 校验失败进行重试；HTTP 层重试由 provider 负责。

---

## 4. 代码结构

### 4.1 新增 `src/core/model_gateway.py`

包含第 3 节的全部类型与 `build_gateway_from_settings`、`set_model_task` / `get_model_task`。

### 4.2 修改 `src/core/llm_client.py`

- `LLMClient.__init__(backend=None, gateway=None)`。
- `LLM_GATEWAY_ENABLED=1` 时从 `get_settings().llm` 构建网关。
- `generate` / `generate_structured` 在网关存在时委托，并保存 `last_usage`。
- `offline` 属性对网关返回“默认链是否全离线”。
- 新增 `uses_gateway` 与 `last_usage`。

### 4.3 修改 `src/core/config_loader.py`

`LLMSettings` 新增：

```python
gateway_enabled: bool = False
models: list[dict[str, Any]] = []
routes: dict[str, Any] = {}
max_tokens_per_call: int = 0
max_cost_usd_per_task: float = 0.0
```

`from_dict` 解析 `models` / `routes` / `budget`，布尔值复用 `_as_bool`。

### 4.4 修改 `src/core/exceptions.py`

新增 `BudgetExceededError(LLMError)`，`code = "budget_exceeded"`，固定 `retryable=False`。

---

## 5. 配置

`config/settings.yaml` 的 `llm` 段新增：

```yaml
llm:
  gateway_enabled: ${LLM_GATEWAY_ENABLED:-false}
  models: []
  routes: {}
  budget:
    max_tokens_per_call: ${LLM_MAX_TOKENS_PER_CALL:-0}
    max_cost_usd_per_task: ${LLM_MAX_COST_USD_PER_TASK:-0}
```

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `LLM_GATEWAY_ENABLED` | `false` | 关闭时完全走旧单后端路径 |
| `LLM_MAX_TOKENS_PER_CALL` | `0` | 0 = 不限；正数会压缩输出预算 |
| `LLM_MAX_COST_USD_PER_TASK` | `0` | 0 = 不限；正数按任务累计成本拒绝 |

模型目录示例（写入 `llm.models` 才会启用多模型；为空时自动生成一个 `default` 模型，继承 `base_url` / `model` / `temperature` 等旧配置）：

```yaml
llm:
  models:
    - name: qwen-max
      provider: openai
      base_url: ${LLM_BASE_URL:-}
      api_key_env: LLM_API_KEY
      model: qwen-max
      input_cost_per_1m: 0.0
      output_cost_per_1m: 0.0
  routes:
    default: [qwen-max]
    node:intent: [qwen-max]
    task:weekly_report: [qwen-max]
```

`.env.example` 同步新增网关三个变量；真实密钥仍只写在本地 `.env`，不提交。

---

## 6. LLMClient 集成

### 6.1 向后兼容

- `generate(system, user)` / `generate_structured(system, user, Model)` 的位置参数不变。
- 现有节点无需修改；`task` / `node` 只是可选提示，缺省时走默认路由。
- 网关失败时仍抛 `LLMError`，与旧行为一致。

### 6.2 用量可见性

```python
client = LLMClient()          # 网关开启时自动构建
answer = client.generate(system, user, task=task_id, node="answer")
usage = client.last_usage     # Usage | None
```

`last_usage` 只反映最近一次调用，适合节点内部日志；聚合查询使用 `gateway.ledger`。

### 6.3 离线与测试

- `LLM_FORCE_OFFLINE=1` 仍优先使用离线后端（未启用网关时）。
- 网关模式下可配置 `provider: offline` 的模型，或将 `base_url` 留空，自动使用离线 provider。
- 测试通过 `LLMClient(gateway=...)` 注入，不触碰网络。

---

## 7. 安全与边界

- **密钥不入库**：`ModelSpec` 只保存环境变量名（`api_key_env`），真实 Key 由 `os.environ` 读取。
- **默认不启用**：不设置 `LLM_GATEWAY_ENABLED` 时行为与 Phase 1 一致。
- **错误统一**：provider / 解析 / 预算错误都收敛为 `LLMError` 或 `BudgetExceededError`，调用方不需要感知 httpx / Pydantic 细节。
- **预算可解释**：超限错误带 `details`，前端或日志可直接展示原因。
- **不记录 prompt / 回复正文**：账本只记录 token / 成本 / 模型 / 延迟等元数据。
- **Provider 隔离**：单模型异常不会击穿整个网关；是否 fallback 由链路决定。

已知边界：

- 账本为进程内存储，重启即清空；跨进程聚合在 5.2 交付。
- 未返回 `usage` 的 provider 使用字符估算，可能与真实计费存在偏差，已用 `estimated_tokens` 标记。
- 仅支持 OpenAI-compatible HTTP 与离线 provider；原生厂商 SDK 不在本阶段。
- 成本单价由配置提供，默认 0；未配置单价时成本显示为 0，不臆造价格。

---

## 8. 改动清单

### 8.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/core/model_gateway.py` | 网关、模型目录、provider、预算、账本 |
| `tests/unit/test_model_gateway.py` | 19 条单测 |
| `docs/upgrade/PHASE5_1_REPORT.md` | 本报告 |

### 8.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/core/llm_client.py` | 网关委托、`last_usage`、可选 task/node |
| `src/core/config_loader.py` | `LLMSettings` 网关字段与解析 |
| `src/core/exceptions.py` | `BudgetExceededError` |
| `config/settings.yaml` | `llm.gateway_enabled` / `models` / `routes` / `budget` |
| `.env.example` | 网关环境变量示例 |
| `README.md` | Phase 5.1 说明 |

### 8.3 未修改

- 现有节点、LangGraph 图、Agent 路由。
- 现有 API URL / 响应结构 / SSE 语义。
- 既有 Qwen 后端与离线后端实现。
- RBAC、审批、工作流。

---

## 9. 验证结果

### 9.1 静态检查

```powershell
python -m ruff check src tests alembic
```

结果：**All checks passed**。

### 9.2 单元测试

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**882 passed**（Phase 4.3 的 863 + 网关 19）。

新增 `tests/unit/test_model_gateway.py` 覆盖：

- 路由优先级：node > task > default；显式 model 绕过路由；未知模型报错。
- 正常调用：usage token、成本计算、账本聚合。
- Fallback：可重试错误、不可重试错误、全链失败（`details.chain`）。
- 预算：token 上限降级、prompt 超限拒绝、任务成本超限拒绝、先放行后拦截。
- 结构化输出：Pydantic 值 + 原始文本 + usage。
- 配置：`LLMSettings` 解析、空目录生成默认 spec。
- 上下文：`set_model_task` / `get_model_task`。
- 离线 provider 端到端。
- `LLMClient` 委托：旧接口、`uses_gateway`、`last_usage`、结构化返回、无网关时保持离线路径。

### 9.3 既有回归

- `tests/unit/test_llm_retry_policy.py` 8 条全部通过，旧 Qwen 后端重试策略未变。
- 全量 882 条单测通过，无既有测试删除或改写。

---

## 10. 已知限制

- 进程内账本不跨重启；5.2 持久化后替代。
- 未配置单价时成本为 0，需要运维按供应商账单填入 `input_cost_per_1m` / `output_cost_per_1m`。
- 空 `models` 时只有一个 `default` 模型，fallback 链只有一项；真正的多模型需要显式配置目录与路由。
- 仅 OpenAI-compatible HTTP；非兼容协议需要新增 provider 适配器。
- 预算的 prompt token 为估算值，极长 prompt 的边界可能略有偏差。

---

## 11. 未完成项与后续

### 11.1 Phase 5.2

- 新增 `model_calls` / `tool_invocations` / `task_events` 表与仓储；
- 将 `UsageLedger` 记录写入持久化存储，提供按 task / run / 时间聚合；
- `GET /api/trace/*` 与成本聚合 API；
- 为节点补充 node/task 上下文，使路由与归因更准确。

### 11.2 Phase 5.3

- 前端 Trace 瀑布图：节点顺序、工具调用、重试、异常；
- token / 成本卡片与异常展示；
- 与任务中心 / 审批中心联动。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备。** 网关核心、预算、fallback、账本与客户端兼容均通过单测；默认关闭，既有 882 条单测全绿，工作区在提交后保持干净。

### 12.2 下一阶段

Phase 5.2：模型调用 / 工具调用 / 任务事件持久化与 Trace API、成本聚合。

### 12.3 停止条件

若出现以下情况应停止并修复：默认配置下行为发生变化、既有 `LLMClient` 调用失败、预算超限仍发起调用、密钥被写入配置或日志、既有单测回归。
