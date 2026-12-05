# Phase 0.5 前后端完整运行验收报告

- 验收日期：2026-12-01
- 验收范围：现有 Vue3 前端 + FastAPI 后端联调，不包含任何 2.0 新模块
- 前端目录：`src/frontend/Vue3`
- 后端入口：`src.api.main:app`
- 验收方式：安装并构建前端；启动真实 FastAPI；使用本机 Microsoft Edge（headless + CDP）逐页访问、点击、提交任务并抓取控制台与网络请求；同时直接请求真实 API 和 DuckDB 数据核对

## 结论摘要

- 前端依赖安装、TypeScript 检查、单元测试、生产构建全部通过。
- 仓库实际 8 个路由均能正常加载，API 均返回真实数据，控制台 0 错误。
- Agent → LangGraph → SSE → 实时步骤 → 回答 → 证据 → 报告 → Markdown 渲染 → 下载链路已跑通。
- 本轮修复了 5 类真实问题：报告 Markdown 未渲染、SSE 步骤映射/收尾错误、断流无提示、首屏空状态误闪、图标包未声明为直接依赖、favicon 404。
- **但 LLM、Milvus、Neo4j 均为离线状态**：自然语言回答是离线占位输出，Text-to-SQL 只生成 `SELECT 1 AS placeholder`，知识图谱为空。因此“真实 AI / 向量库 / 图数据库集成”不能判定为通过。
- 结论：前端工程与联调链路具备进入 Phase 1 的条件；**live LLM / Milvus / Neo4j 集成项不具备**，必须在 Phase 1 前或初期补齐并重新验收。

---

## 1. Node/npm 环境及版本

### 1.1 初始环境

验收开始时本机 `PATH` 中没有 `node`、`npm`、`pnpm`、`yarn`，前端目录也没有 `node_modules`。项目未修改系统环境，而是使用官方发行版的可移植 Node：

| 项目 | 版本 / 路径 |
| --- | --- |
| Node.js | v22.23.5（win-x64 便携版） |
| npm | 10.9.9 |
| 获取方式 | 官方 dist 的国内镜像 `registry.npmmirror.com/-/binary/node/v22.23.5/`，与 nodejs.org 发行物一致 |
| 使用方式 | 仅在该次命令的 `PATH` 前追加便携目录，未全局安装、未改系统配置 |

选择 v22.23.5 的原因：项目使用 Vite 7，要求 Node `^20.19.0 || >=22.12.0`；v22.23.5 满足要求，且属于 Node 22 LTS 线。

### 1.2 后端运行环境

| 项目 | 版本 |
| --- | --- |
| Python | 3.11.9 |
| uvicorn | 0.54.0 |
| FastAPI | 0.141.1 |

后端启动命令：

```bash
python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
```

验收时使用的离线约束环境变量：

```text
EMBEDDING_FORCE_OFFLINE=1
LLM_FORCE_OFFLINE=1
HF_HUB_OFFLINE=1
```

这些变量只影响外部服务（LLM / 向量嵌入）的调用方式，不影响真实 DuckDB、真实知识库文件、真实评测产物和真实报告生成。

---

## 2. 前端依赖安装情况

### 2.1 清单与锁文件

- `package.json`：`eae-vue3@0.6.0`
- `package-lock.json`：`lockfileVersion: 3`
- 安装命令：`npm ci`（严格按锁文件安装，未使用 `npm install` 重新解析版本）

首次安装结果：`added 252 packages in 34s`。

### 2.2 依赖版本

未升级 Vue、Element Plus、Vite、TypeScript、vue-tsc、Vitest 等核心依赖，锁文件中的版本保持不变：

| 依赖 | 锁文件版本 |
| --- | --- |
| vue | 3.5.x |
| vue-router | 4.5.x |
| element-plus | 2.10.x |
| vite | 7.3.6 |
| vue-tsc | 2.2.x |
| vitest | 5.0.3 |
| echarts | 5.5.x |

### 2.3 本轮依赖修正

`Sidebar.vue`、`Header.vue`、`KnowledgeView.vue`、`GraphView.vue` 中有 4 处直接 `import '@element-plus/icons-vue'`，但该包此前只作为 Element Plus 的**间接依赖**存在，未在 `package.json` 中声明。

本轮将其显式声明为直接依赖，版本仍锁定为已有的 `2.3.2`，未升级：

- `package.json`：新增 `"@element-plus/icons-vue": "^2.3.2"`
- `package-lock.json`：根 `packages[""].dependencies` 增加同一行（diff 仅 1 行）

修正后重新执行 `npm ci` 成功（252 包），证明清单与锁文件一致。

---

## 3. TypeScript 检查结果

命令：

```bash
npm run type-check   # vue-tsc -b
```

结果：**通过，0 diagnostics，exit code 0**。

在修复报告 Markdown 渲染、Trace 状态、首屏 loading 之后，均重新执行过类型检查，最后一次仍为通过。

ESLint（只检查、不自动修复）：

```bash
npx eslint . --ext .vue,.ts,.tsx
```

结果：**0 error / 0 warning**。本轮新增的 Markdown 渲染器最初触发 `no-control-regex`，已改用私用区占位符后通过。

---

## 4. 生产构建结果

命令：

```bash
npm run build   # vue-tsc -b && vite build
```

结果：**构建成功**。

| 产物 | 大小 | gzip |
| --- | --- | --- |
| `dist/index.html` | 0.75 kB | 0.48 kB |
| `dist/assets/index-*.css` | 378.67 kB | 51.22 kB |
| `dist/assets/index-*.js` | 2,186.45 kB | 724.24 kB |

- Vite 版本：7.3.6
- 转换模块数：2,282
- 构建耗时：约 15.4 s
- 仅有“单个 chunk 大于 500 kB”的提示，这是性能提示，**不是构建错误**；本轮未做代码分包，避免超出“只修真实问题”的范围。

前端单元测试：

```bash
npm test   # vitest run
```

结果：**4 个测试文件、19 个测试全部通过**（原有 14 个 + 新增 Markdown 渲染 5 个）。

---

## 5. 八个页面逐项验证结果

仓库实际路由以 `src/router/index.ts` 为准，共 8 个：

`/dashboard`、`/tasks`、`/analytics`、`/knowledge`、`/graph`、`/reports`、`/evaluation`、`/settings`。

验证环境：真实 Vite dev server（127.0.0.1:5173）+ 真实 FastAPI（127.0.0.1:8000）+ 真实 DuckDB / 知识库 / artifacts。浏览器为本机 Edge headless，逐页等待网络与渲染完成后抓取 DOM、截图、console、pageerror、requestfailed、API 响应。

| 路由 | 页面 | 加载 | 数据 | 空/错误状态 | 图表/按钮 | 结论 |
| --- | --- | --- | --- | --- | --- | --- |
| `/dashboard` | 工作台 | 正常 | `/health` 4 行真实状态 | 无数据时有空态；错误有提示 | 刷新按钮触发 `/health` | 通过 |
| `/tasks` | AI 任务 | 正常 | 任务历史、结果、证据、Trace | 提交前有空态；失败有明确错误 | 提交 / 重新流式执行 / 导出 | 通过 |
| `/analytics` | 数据分析 | 正常 | 5 个 KPI、38 个月趋势、Top10 | 延迟加载时只显示 loading，不误报“不可用” | 3 个 ECharts canvas；刷新触发 2 个 API | 通过 |
| `/knowledge` | 企业知识 | 正常 | 27 篇真实文档 | 检索无结果时显示“未检索到文档” | 检索、详情抽屉 | 通过 |
| `/graph` | 知识图谱 | 正常 | Neo4j 离线时 0 实体/关系 | 明确显示“Neo4j 未连接” | 检索 API 返回 200 空列表 | 通过（离线降级） |
| `/reports` | 报告中心 | 正常 | 每次运行生成真实报告 | 无报告时有空态；失败有错误 | 刷新、预览、下载 | 通过 |
| `/evaluation` | 实验评测 | 正常 | 5 基线 + 5 消融真实 artifacts | 延迟加载时不误报“不可用” | 1 个 ECharts canvas；刷新 | 通过 |
| `/settings` | 系统设置 | 正常 | `/health` 真实运行时状态 | 只读；错误有提示 | 刷新 | 通过 |

### 5.1 Dashboard

- 表格展示 4 个组件：LLM `offline (no endpoint configured)`、Embedding `ok (fake)`、Milvus `offline`、Database `ok`。
- 点击刷新后 `/health` 请求数增加，数据保持一致。
- 无 console 错误。

### 5.2 AI 任务页

- 初始显示：输入提示、暂无任务、提交后查看结果、尚无执行记录、执行任务后显示依据。
- 提交后任务历史、结果面板、执行过程、证据面板、工具调用均出现。
- 任务历史行可点击回填结果；`重新以流式执行` 可重新触发 SSE。
- 导出 Markdown / JSON 均能生成真实文件（内容来自当前结果）。
- 详见第 7 节。

### 5.3 数据分析

真实数据（来自 DuckDB）：

- 订单行数：121,317
- 客户数：19,119（有开票记录的 distinct CustomerID）
- 产品数：266
- 销售额：109,846,380.9 元
- 行均价：905.45 元
- 月度趋势：38 个月
- 供应商 Top10、客户 Top10 均有真实名称与金额
- 订单统计：发票总数 31,465，红字发票 0，区间 2022-06-06 至 2025-07-06

图表：3 个 ECharts canvas 正常渲染。

加载状态：人为把 `/api/analytics/summary` 延迟 1.8 s，加载期间按钮为 loading，页面**没有**出现“数据集不可用”的误报；加载完成后 KPI 与图表出现。

### 5.4 企业知识

- 列表：27 篇真实 Markdown 文档，来自 `data/knowledge_base/`。
- 标题/ID 检索：输入 `Leave` 返回 1 篇 `hr-0002-leave-management-policy`。
- 空状态：输入不存在的 `zzz-no-such-document` 返回 0 篇，显示“未检索到文档”。
- 详情：点击行打开抽屉，真实调用文档内容接口，正文 887 字符。
- 说明：知识库页面按“标题 / 文档 ID”检索，不提供全文检索；`年假` 这类内容词返回 0 属于当前设计，不是接口故障。Agent 的 RAG 检索仍能召回知识库内容（见第 8 节）。

### 5.5 知识图谱

- Neo4j 未配置/离线时，页面明确显示：
  “Neo4j 未连接（未设置 NEO4J_PASSWORD 或服务离线）。实体与关系列表为空，图谱视图不可用。”
- 实体 0、关系 0、legacy graph canvas 0。
- 在搜索框输入 `customer` 并点击检索，`/api/graph/entities?search=customer` 返回 200 空数组，页面保持离线空态，控制台无错误。
- **图谱 ECharts 渲染未被真实数据触发**，因为 Neo4j 离线。

### 5.6 报告中心

- 未运行任务前：真实空态“暂无报告……”。
- 运行任务后：报告列表出现，字段包括标题、请求 ID、证据数、校验结论、生成时间。
- 预览抽屉：显示请求 ID、生成时间、证据数、正文字符数，以及渲染后的 Markdown。
- Markdown 渲染验证：正文是 `DIV`，包含 `<h1>`、`<h2>`、`<blockquote>`、`<ol>/<ul>`、31 个 `<li>`，不再是原始 `<pre>` 文本。
- 下载：抽屉内链接成功下载 `.md` 文件（实测 4,474 字节），文件头为 `# 企业AI员工报告`。
- 后端下载响应头：`Content-Type: text/markdown; charset=utf-8`，`Content-Disposition: attachment; filename="report-*.md"`。

### 5.7 实验评测

- `/api/evaluation/summary` 返回 `available: true`。
- 基线表 5 行、消融表 5 行，数据来自 `artifacts/phase5/baseline_ablation_summary.json`。
- 1 个 ECharts canvas 正常渲染。
- 刷新按钮触发重新请求。
- 说明：`verification` 字段为空对象，因为当前仓库没有 Phase 4 verification artifact；页面按现有数据展示，不是前端错误。

### 5.8 系统设置

- 展示 `/health` 的 LLM / Embedding / 向量库 / DuckDB 状态。
- 构建配置为服务端固定文案（hybrid 检索、动态路由、结果验证），与 `src/api/main.py` 一致。
- 刷新触发 `/health`。
- 加载期间人为延迟 `/health`，页面保持 loading，不误显示空表。

---

## 6. 前后端 API 联调结果

所有请求均经过 Vite 代理访问真实 FastAPI，未使用 Mock、未在前端硬编码业务数据。

| 接口 | 方法 | 结果 | 真实数据摘要 |
| --- | --- | --- | --- |
| `/health` | GET | 200 | `status=ok`、`llm=offline`、`embedding=ok (fake)`、`milvus=offline`、`database=ok` |
| `/api/analytics/summary` | GET | 200 | `available=true`，5 个 KPI |
| `/api/analytics/trends` | GET | 200 | 38 个月、Top10 供应商、Top10 客户、订单统计 |
| `/api/knowledge/documents` | GET | 200 | 27 篇；`?q=Leave` 返回 1 篇 |
| `/api/knowledge/documents/{id}` | GET | 200 | 文档元数据 |
| `/api/knowledge/documents/{id}/content` | GET | 200 | 真实 Markdown 正文 |
| `/api/graph/entities` | GET | 200 | 空数组（Neo4j 离线） |
| `/api/graph/relations` | GET | 200 | 空数组（Neo4j 离线） |
| `/api/evaluation/summary` | GET | 200 | 5 基线 + 5 消融 |
| `/api/tasks` | GET | 200 | 任务历史随运行增长 |
| `/api/tasks` | POST | 200 | 阻塞式任务可创建 |
| `/api/reports` | GET | 200 | 每次运行生成 1 条报告 |
| `/api/reports/{id}` | GET | 200 | 含 Markdown 正文 |
| `/api/reports/{id}/download` | GET | 200 | `text/markdown` 附件 |
| `/api/chat` | POST | 200 | 阻塞式完整响应 |
| `/api/chat/stream` | POST | 200 | SSE 事件流 |

页面侧刷新按钮均产生对应 API 请求（例如 Dashboard 10→11、Analytics 12→14、Graph 12→14、Reports 11→12、Evaluation 11→12），说明按钮执行的是真实操作，不是静态装饰。

---

## 7. Agent + SSE 完整流程结果

### 7.1 实际 SSE 事件序列

对 `POST /api/chat/stream` 抓取到的原始事件：

```text
task_started   step=intent          status=running
step           step=intent          status=ok
routing        step=route           status=ok
tool_started   step=execute         status=running
tool_completed step=execute         status=ok
answer         step=answer          status=ok
verification   step=claim_extraction      status=ok
verification   step=evidence_collection   status=ok
verification   step=verification          status=ok
guard          step=answer_guard           status=ok
completed      step=end                    status=ok
```

### 7.2 前端实时步骤

浏览器中每 250 ms 采样 Trace DOM，观察到步骤在流式过程中逐步出现，而不是等最终结果一次性渲染：

- 样例 1（SQL 路由）：
  - ~0.25 s：任务理解 ok → 动态路由 running
  - ~0.52 s：动态路由 ok → 工具：multi_tool → 结果验证 → 安全检查，全部 ok
- 样例 2（RAG 路由）：~0.25 s 内完成同样结构。

最终 Trace（修复后）：

```text
任务理解     data_query
动态路由     sql
工具：multi_tool
结果验证     支持 0 / 不支持 0 / 冲突 0
安全检查     ok
```

不存在多余的 `intent` 行，也不存在永远停在 running 的步骤。

### 7.3 输入 → 后端 → LangGraph → 回答 → 证据

- 自然语言输入：`统计最近三个月销售额并分析增长趋势` → 路由 `sql`，意图 `data_query`
- 自然语言输入：`年假政策是什么？` → 路由 `rag`，意图 `knowledge_query`
- 证据面板：
  - SQL 路由：1 条 evidence，`source_type=duckdb`
  - RAG 路由：5 条 evidence，`source_type=milvus`，来自真实知识库文档
- 工具调用面板：显示 `sql` / `rag` 的 ok、耗时
- 回答面板：正常展示后端返回的 `answer`

**限制**：由于 LLM 离线，`answer` 实际是离线占位模型对提示词的回显（包含“用户问题 / 意图 / 路由 / 数据查询结果 / 知识库检索结果 / 请按系统要求作答”），不是自然语言分析结论。前端展示链路正常，但**回答内容质量不能判定为通过**。

### 7.4 报告生成、Markdown 渲染、下载

- 每次运行（`/api/chat` 或 `/api/chat/stream`）后端生成 1 份报告。
- 报告中心可列出、预览、下载。
- 预览正文由前端安全 Markdown 渲染器转换为 HTML（标题、段落、引用、有序/无序列表、代码、分隔线）；
- 下载接口返回 `text/markdown` 附件，文件内容与预览一致；
- 客户端“导出 Markdown / JSON”也能从当前结果生成文件。

### 7.5 失败、断流与重试

| 场景 | 实际行为 | 结论 |
| --- | --- | --- |
| 流式请求被强制中断（abort） | 结果显示“失败”，Trace 出现“执行失败 / Failed to fetch”，输入框恢复可用，AI 消息提示“执行失败，请查看执行过程面板” | 通过 |
| SSE 连接建立后未收到 `completed` 就结束 | 修复后 Trace 出现“执行失败 / 连接已中断，未收到完成事件”，AI 消息提示重试，输入框恢复 | 通过 |
| 失败后重新执行 | `重新以流式执行` 可再次发起 SSE，Trace 重建并正常完成 | 通过 |
| 完整请求模式 | 选择“完整请求”后只调用 `POST /api/chat`，未调用 `/api/chat/stream`；结果、历史、导出正常 | 通过 |
| 自动重连 | 前端**没有**实现自动重连；断流后由用户手动重试 | 已知现状，非本轮新增 |

---

## 8. 真实数据验证结果

| 验证项 | 结果 | 证据 |
| --- | --- | --- |
| 业务数据库可查询 | 通过 | 直接调用 `SQLExecutor`：`SELECT COUNT(*) FROM Sales_Orders` = **31,465** |
| 分析页聚合 | 通过 | 121,317 订单行、19,119 客户、266 产品、销售额 109,846,380.9、38 个月、31,465 发票 |
| Text-to-SQL | **未通过（受 LLM 离线影响）** | `POST /api/chat` 返回 `sql = "SELECT 1 AS placeholder"`，evidence 也是 placeholder |
| 知识检索（列表/详情） | 通过 | 27 篇真实文档；`q=Leave` 命中 1 篇；详情正文 887 字符 |
| Agent RAG 检索 | 部分通过 | 能召回 5 条真实知识库内容；但 Embedding 为 fake、Milvus 离线，score≈0.016，相关性弱（问“年假”也召回差旅报销等） |
| 知识图谱查询 | **未通过（Neo4j 离线）** | `/api/graph/entities`、`/relations` 均为空数组，页面显示离线卡片 |
| 评估摘要 | 通过 | `available=true`，5 基线 + 5 消融，来自真实 `artifacts/phase5` |
| 报告生成与下载 | 通过 | 报告正文由真实运行结果装配；下载为真实 Markdown 文件 |
| Mock / 硬编码数据 | 未使用 | 页面数字均来自 API；SQL/RAG 的占位输出是后端离线 fallback，已在报告中明确标注为未通过 |

补充说明：

- 报告和任务存储是**进程内内存存储**（现有设计）。同一后端进程内刷新页面数据仍在；重启后端会清空。本轮未把“跨进程持久化”判定为通过。
- 验收结束时列表中的 6~8 条任务/报告来自本轮多次真实提交，不是预置数据。

---

## 9. 浏览器控制台错误

### 9.1 修复前

- `/dashboard` 出现 1 条 console error：
  `Failed to load resource: the server responded with a status of 404 (Not Found)`
- 定位为 `GET /favicon.ico` 404（`index.html` 未声明 favicon）。

### 9.2 修复后

对 8 个路由重新逐页采集：

| 指标 | 结果 |
| --- | --- |
| console error | 0 |
| console warning | 0 |
| pageerror | 0 |
| requestfailed | 0 |
| 4xx/5xx API 响应 | 0 |

### 9.3 预期内的错误

在“强制中断 SSE”测试中，浏览器控制台出现：

```text
Failed to load resource: net::ERR_FAILED
```

这是测试主动 abort 请求导致的预期网络错误，页面已正确进入失败态，不属于应用缺陷。

---

## 10. 修复文件及原因

| 文件 | 修复内容 | 原因 | 验证 |
| --- | --- | --- | --- |
| `src/frontend/Vue3/index.html` | 增加内联 SVG favicon | 消除每个页面 `/favicon.ico` 404 控制台错误 | 8 页 console error 归零 |
| `src/frontend/Vue3/src/views/tasks/TasksView.vue` | ① 将 SSE `step=intent` 映射到“任务理解”；② `onDone` 收尾所有 running 步骤；③ 未收到 `completed` 时显式提示“连接已中断” | 原实现出现多余 `intent` 行、`安全检查` 永远 running、断流静默无提示 | 重跑 SSE：5 个步骤全部 ok；断流出现明确失败提示 |
| `src/frontend/Vue3/src/utils/markdown.ts`（新增） | 无依赖、安全的 Markdown 子集渲染器：先转义 HTML，仅允许 http(s) 链接 | 报告中心此前用 `<pre>` 原样显示 Markdown，不满足“Markdown 报告正常渲染” | 报告抽屉出现 h1/h2/blockquote/31 个 li |
| `src/frontend/Vue3/src/utils/markdown.test.ts`（新增） | 5 个测试：标题/强调、HTML 转义、`javascript:` 不链接化、引用/列表/代码/分隔线、列表续行 | 保证 `v-html` 安全与渲染正确 | Vitest 全通过 |
| `src/frontend/Vue3/src/views/reports/ReportsView.vue` | 用 `computed + renderMarkdown + v-html` 替换 `<pre>`，补充 Markdown 样式 | 同上 | 预览与下载内容一致 |
| `src/frontend/Vue3/src/views/analytics/AnalyticsView.vue` | `loading` 初始值改为 `true` | 首帧可能误闪“数据集不可用” | 延迟 API 测试：加载期无 alert |
| `src/frontend/Vue3/src/views/evaluation/EvaluationView.vue` | 同上 | 首帧可能误闪“评测结果不可用” | 延迟 API 测试通过 |
| `src/frontend/Vue3/src/views/knowledge/KnowledgeView.vue` | 同上 | 首帧可能误闪“未检索到文档” | 延迟 API 测试通过 |
| `src/frontend/Vue3/src/views/reports/ReportsView.vue` | 同上 | 首帧可能误闪“暂无报告” | 延迟 API 测试通过 |
| `src/frontend/Vue3/src/views/settings/SettingsView.vue` | 同上 | 首帧空表闪烁 | 延迟 API 测试通过 |
| `src/frontend/Vue3/src/views/graph/GraphView.vue` | 同上 | 首帧空实体闪烁 | 延迟 API 测试通过 |
| `src/frontend/Vue3/src/views/dashboard/DashboardView.vue` | 同上 | 首帧“暂无数据”闪烁 | 延迟 API 测试通过 |
| `src/frontend/Vue3/package.json` | 显式声明 `@element-plus/icons-vue: ^2.3.2` | 4 个文件直接 import，但此前仅靠间接依赖，干净安装存在风险 | `npm ci` 成功，版本仍为 2.3.2 |
| `src/frontend/Vue3/package-lock.json` | 根依赖增加同一行 | 与 package.json 保持一致 | lock diff 仅 1 行 |

未修改后端业务代码，未新增 2.0 模块，未升级任何核心依赖。

---

## 11. 未验证功能及原因

| 功能 | 状态 | 原因 / 影响 |
| --- | --- | --- |
| LLM 自然语言回答 | **未验证** | `/health` 显示 `llm=offline (no endpoint configured)`；回答是提示词回显，无法验证真实生成质量 |
| Text-to-SQL | **未通过** | 依赖 LLM；离线时返回 `SELECT 1 AS placeholder`，无法验证真实 SQL 生成与业务语义 |
| Milvus 向量检索 | **未验证** | `milvus=offline`，当前使用 in-memory fake store + fake embedding；能召回真实知识库文件，但不是 live 向量库集成 |
| Neo4j 知识图谱 | **未验证** | 未配置/服务离线；实体、关系、图谱 ECharts 均为空 |
| Embedding 质量 | **未验证** | `embedding=ok (fake)`；RAG 分数约 0.016，相关性不足 |
| 真实评测链路 | 部分 | 展示的是真实 Phase 5 artifacts；Phase 4 verification artifact 缺失，页面不显示该校验块 |
| 多浏览器兼容 | 未验证 | 仅使用本机 Microsoft Edge headless；未测 Chrome/Firefox/Safari/移动端 |
| 人工视觉验收 | 未完成 | 使用 DOM/截图自动验收，未做人工逐像素检查 |
| Docker / 容器化 | 未验证 | 本机无 Docker 环境 |
| 任务/报告跨进程持久化 | 未验证 | 现有实现为进程内内存存储，重启后端即清空 |
| 知识库详情 Markdown 渲染 | 未修复 | 详情抽屉仍以 `<pre>` 显示原文（含 frontmatter）；本轮只按要求修复“报告” Markdown 渲染 |
| SSE 自动重连 | 不存在 | 前端无自动重连逻辑；断流后需用户手动重试 |

---

## 12. 是否具备进入 Phase 1 的条件

### 12.1 已具备

- Node/npm 工具链可复现：`npm ci` → `type-check` → `test` → `build` 全部通过。
- 8 个真实路由全部可加载，API 均联通，页面无控制台错误。
- Agent 工作台的 SSE、实时步骤、证据、报告、Markdown 渲染、下载链路已完整跑通。
- 真实 DuckDB、真实知识库文件、真实评测 artifacts、真实报告生成均已验证。
- 本轮修复的问题均有构建/测试/浏览器验证，没有用 Mock 或硬编码掩盖。

### 12.2 尚不具备

以下属于 Phase 1 的**前置外部依赖**，不是前端代码问题：

1. 启动并配置真实 LLM 端点，验证自然语言回答与 Text-to-SQL。
2. 启动 Milvus（或明确替换为可用的向量后端），使用真实 embedding，验证 RAG 相关性与延迟。
3. 启动 Neo4j 并导入图谱，验证实体/关系查询与图谱 ECharts 渲染。
4. 在 live 服务下重新执行本报告的 Agent + SSE + 证据 + 报告链路验收。
5. 补充任务/报告持久化方案（如 Phase 1 需要跨重启保留）。
6. 进行 Chrome/Firefox 与人工视觉验收（如发布要求覆盖多浏览器）。

### 12.3 判定

- **前端工程、页面骨架、前后端联调、SSE 与报告链路：具备进入 Phase 1 的条件。**
- **“真实 AI / 向量库 / 图数据库集成”验收：不具备通过条件**，必须等 LLM、Milvus、Neo4j 上线后重新验收；在此之前不得把 Text-to-SQL、RAG live 集成、知识图谱标记为通过。

建议 Phase 1 启动顺序：先补齐 LLM/Milvus/Neo4j 运行环境 → 重跑 Phase 0.5 的第 7、8 节 → 再进入 2.0 功能开发。

---

## 附：复现命令

```bash
# 前端
cd src/frontend/Vue3
npm ci
npm run type-check
npm test
npm run build
npm run dev -- --host 127.0.0.1 --port 5173

# 后端（另开终端）
python -m uvicorn src.api.main:app --host 127.0.0.1 --port 8000
```

浏览器访问：`http://127.0.0.1:5173/dashboard`（其余路由见第 5 节）。
