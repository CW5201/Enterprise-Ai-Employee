# Phase 5.3 前端 Agent Trace / 成本界面 交付报告

- 交付日期：2026-12-12
- 交付范围：Vue3 Agent Trace 页面、节点瀑布图、模型 / 工具 / 事件明细、token 与成本卡片、任务页入口、前端工具函数与单测
- 明确不包含：后端接口变更、新的权限码、Trace 采样 / 归档、图表库新增依赖
- 基线提交：`c812c43`（`feat: Phase 5.2 trace persistence, trace API and cost aggregation`）
- 工作分支：`main`
- 结论先行：**在不改动后端 API 和既有页面的前提下，新增 `/trace` 页面：输入 `request_id` 即可查看节点瀑布、模型调用、工具调用、任务事件和成本聚合；`AI 任务` 页可直接跳转；Trace 关闭时页面明确显示“未启用”，不报错、不伪装成空任务。**

---

## 1. 阶段目标与范围

### 1.1 来源

Phase 5.2 已提供 5 个只读 Trace API：

- `GET /api/trace/tasks/{request_id}`
- `GET /api/trace/model-calls`
- `GET /api/trace/tool-invocations`
- `GET /api/trace/events`
- `GET /api/trace/costs`

5.3 负责把这些能力变成可用的工作台界面。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 页面 | `src/views/trace/TraceView.vue` |
| 路由 | `/trace`，标题 `Agent Trace` |
| 导航 | 侧边栏新增 `Agent Trace` |
| 入口 | `AI 任务` 结果面板新增「查看 Trace」，携带 `request_id` 跳转 |
| API | `src/api/trace.ts`：5 个端点 + 查询串构造 |
| 类型 | `src/types/index.ts`：`TaskTrace`、`TraceModelCall`、`TraceToolInvocation`、`TraceTaskEvent`、`TraceCostSummary` |
| 工具 | `src/utils/trace.ts`：瀑布布局、耗时汇总、token / 成本 / 延迟格式化 |
| 测试 | `src/utils/trace.test.ts`（10 条）、`src/api/trace.test.ts`（4 条） |

### 1.3 明确不做

- 不新增或修改后端路由与响应字段。
- 不引入 ECharts 之外的新依赖；本页使用原生 DOM 条形图，避免为一个瀑布图增加体积。
- 不新增权限码，仍由后端 `tasks:read` 控制。
- 不做自动轮询、实时订阅或跨任务对比。
- 不展示 prompt / 答案原文；只展示后端已脱敏的元数据。

---

## 2. 设计选择

### 2.1 以 `request_id` 为主键，而不是任务列表

Trace 的天然检索键是 `request_id`。任务列表只存摘要字段，无法可靠还原每次运行；因此页面以 `request_id` 为输入，并支持从任务结果页一键跳转。URL 同步 `?request_id=`，刷新和分享都能回到同一次运行。

### 2.2 瀑布图用原生 DOM

`stage` 事件只包含节点名、状态和 `latency_ms`，没有开始时间戳。页面按记录顺序累加偏移，用百分比定位条形。相比引入图表库：

- 不增加打包体积；
- 不需要为动态高度和响应式做额外适配；
- 单任务节点数量有限（通常十几个），DOM 足够。

### 2.3 关闭态是明确状态，不是错误

`TaskTrace.enabled=false` 时页面展示 warning alert，说明服务端 `TRACE_ENABLED=false`，并提示开启后重新执行。这样用户不会把“未启用”误判为“任务没有数据”或接口故障。

### 2.4 无 `request_id` 时展示最近调用

首次进入页面没有输入时，加载最近 20 条模型调用与全局成本汇总，让用户能发现可查看的运行，而不是面对空白页。点击「查看」会带上该调用的 `request_id` 进入详情。

### 2.5 只读、无副作用

页面不触发任务执行、不写库、不修改配置。所有请求都是 GET；所有失败只显示错误提示，不影响其他页面。

---

## 3. 页面结构

```text
Agent Trace
├─ 顶部：request_id 输入 / 查询 / 刷新
├─ 错误提示（可选）
├─ Trace 详情
│  ├─ 未启用提示（enabled=false）
│  ├─ 概览卡片：模型调用、总 Token、总成本、工具调用、任务耗时
│  ├─ 节点瀑布：stage 名称、状态、条形、耗时
│  ├─ 模型调用表 + 成本按模型表
│  ├─ 工具调用表
│  └─ 任务事件表（可展开 JSON data）
└─ 无 request_id
   ├─ 使用说明
   └─ 最近模型调用 + 全局成本
```

### 3.1 概览卡片

| 卡片 | 来源 |
| --- | --- |
| 模型调用 | `costs.calls` + `model_calls.length` |
| 总 Token | `costs.total_tokens`，并显示输入 / 输出拆分 |
| 总成本 | `costs.cost_usd` |
| 工具调用 | `tool_invocations.length`，并显示失败次数 |
| 任务耗时 | `task_finished.data.total_ms`，缺失时回退 stage 之和 |

### 3.2 模型调用表

展示节点、模型 / provider、token、成本、延迟、标记（估算 token、离线、fallback）。节点列直接对应 `intent`、`routing`、`answer_generation` 等 stage，可与瀑布图对照。

### 3.3 工具与事件

工具表展示 ok / fail、耗时、错误、审计 ID；事件表展示类型、节点、状态和一行摘要，展开可查看完整 `data` JSON。事件类型用中文标签（任务开始 / 任务完成 / 任务失败 / 节点执行）。

---

## 4. 数据与 API 接入

`src/api/trace.ts`：

```ts
getTaskTrace(requestId)
listModelCalls({ request_id?, task?, model?, limit?, offset? })
listToolInvocations({ request_id?, task?, tool?, ok?, limit?, offset? })
listTaskEvents({ request_id?, task?, type?, limit?, offset? })
getCostSummary({ request_id?, task? })
```

- 复用既有 `client`，自动处理 base URL、超时与统一错误；
- `request_id` 经 `encodeURIComponent`，避免特殊字符破坏路径；
- `buildTraceQuery` 只序列化非空值，`false` 和 `0` 会保留；
- 页面错误统一转成可读字符串展示。

---

## 5. 瀑布图算法

`buildStageWaterfall(events, totalMs?)`：

1. 只保留 `type === 'stage'` 且 `node` 非空的事件；
2. 按记录顺序累加 `latency_ms`，得到每行的 `offsetMs`；
3. 以 `max(上报总耗时, stage 之和, 1)` 为时间轴跨度；
4. `offsetPct = offsetMs / span * 100`；
5. `widthPct = clamp(latencyMs / span * 100, 1.5, 100)`，零耗时的错误节点仍可见；
6. 状态为 `error` 的条形用危险色，其余用主色。

`traceTotalMs` 优先使用 `task_finished.data.total_ms`，缺失时回退 `stageTotalMs`。这样即使 SSE 运行没有写完成事件，瀑布仍能按节点耗时展示。

---

## 6. 成本与 token 展示

| 函数 | 规则 |
| --- | --- |
| `formatTokens` | 千分位；空值显示 `—` |
| `formatCost` | 0 显示 `$0.0000`；小于 1 美分显示 6 位小数，否则 4 位 |
| `formatMs` | `<1000` 显示 `xx.x ms`，否则 `x.xx s` |

成本按模型表来自 `costs.by_model`，展示每个模型的调用次数、token 与成本。由于 legacy 路径 token 为估算，模型表中该记录会带 `estimated_tokens` 标记；离线调用带 `offline` 标记。

---

## 7. 空态、关闭态与错误态

| 场景 | 表现 |
| --- | --- |
| 未输入 request_id | 使用说明 + 最近模型调用 |
| Trace 关闭 | warning：“Agent Trace 未启用”，并说明不会写记录 |
| 任务无记录 | 各面板显示“没有 … 记录”，不报错 |
| 请求失败 | 顶部 error alert，保留当前页面 |
| 最近调用失败 | 最近调用面板内 error alert |
| 刷新 | 保留当前 request_id 重新请求 |

---

## 8. 入口与导航

- 侧边栏新增 `Agent Trace`（`TrendCharts` 图标），位于「工作流设计」之后；
- 路由 `/trace`，支持 `?request_id=`；
- `AI 任务` → 结果面板 → 「查看 Trace」：
  ```ts
  router.push({ name: 'trace', query: { request_id: result.request_id } })
  ```
- 页面监听路由 query 变化；从其他页面跳入时自动加载，避免重复点击。

---

## 9. 类型与可测性

所有响应类型集中在 `src/types/index.ts`，字段与 Phase 5.2 API 一致，避免页面里散落 `any`。

纯逻辑抽到 `src/utils/trace.ts` 与 `src/api/trace.ts`：

- 瀑布布局不依赖 Vue / DOM，可直接单测；
- 查询串构造不依赖 axios，可验证空值、布尔值与编码；
- 格式化函数有明确边界（0、空值、秒 / 毫秒）。

组件本身保持薄：只负责加载、错误状态和渲染。

---

## 10. 验证

### 10.1 前端类型检查

```text
npm run type-check
vue-tsc -b
（无错误）
```

### 10.2 前端单测

```text
npm test
Test Files  10 passed (10)
Tests       51 passed (51)
```

新增 14 条：

- `src/utils/trace.test.ts`：顺序偏移、无总耗时回退、忽略非 stage / 无节点事件、错误条可见、stage 求和、总耗时优先级、token / 成本 / 延迟格式化、事件标签；
- `src/api/trace.test.ts`：查询串序列化、空值过滤、`false` 保留与 URL 编码、空查询。

### 10.3 生产构建

```text
npm run build
✓ 2306 modules transformed
dist/assets/index-*.js   2,244.37 kB │ gzip: 738.16 kB
✓ built in 14.98s
```

仅有 Vite 既有的大 chunk 提示，与本次改动无关。

### 10.4 ESLint

```text
npx eslint src --ext .vue,.ts,.tsx
（无错误）
```

### 10.5 后端回归

本阶段未修改 Python 代码；Phase 5.2 已确认 907 条单测与 69 条真实 PostgreSQL 集成通过。前端只消费既有只读接口。

---

## 11. 已知限制与后续

- 瀑布图依赖 `stage` 事件的记录顺序；并发执行多个节点时无法还原真实重叠区间（Phase 5.2 事件不含开始时间戳）。
- 单次只展示一个任务的 Trace，暂不支持跨任务对比或时间范围筛选。
- 最近调用固定 20 条，暂未加分页。
- 未接入自动刷新 / WebSocket；长任务需手动刷新。
- 若后端 `TRACE_STORE=memory`，进程重启后历史记录消失，页面会显示空数据。
- 后续可考虑：为事件补充开始/结束时间戳、增加成本趋势图、按部门筛选、导出 Trace JSON。

---

## 12. 结论与交付清单

Phase 5.3 把 5.2 的只读 Trace API 接成完整的前端可观测页面：从任务结果一键进入，查看节点瀑布、模型与工具明细、事件与成本；Trace 关闭时明确提示，不影响既有功能。

交付清单：

- [x] `/trace` 页面与路由
- [x] 侧边栏导航
- [x] `AI 任务` 结果页「查看 Trace」入口
- [x] 5 个 Trace API 客户端与类型
- [x] 节点瀑布图与耗时汇总
- [x] token / 成本卡片与按模型聚合
- [x] 模型、工具、事件明细表
- [x] 关闭态 / 空态 / 错误态
- [x] 14 条前端单测
- [x] `type-check` / `test` / `build` / `eslint` 通过
- [x] 本报告与 README 更新
