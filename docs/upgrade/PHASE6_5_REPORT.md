# Phase 6.5 Evaluation Center 任务化 交付报告

- 交付日期：2026-12-15
- 交付范围：可提交 / 可观测 / 可持久化的评测任务（API + 迁移 0011 + 后台执行器 + Vue3 页面）、单测与真实 PostgreSQL 集成测试
- 明确不包含：完整安全测试矩阵（6.6）、在线模型（公网 LLM）评测、评测结果跨实例调度
- 基线提交：`b56716c`（`feat: Phase 6.4 rate limit / audit chain / secret refs`）
- 工作分支：`main`
- 结论先行：**Evaluation Center 从「只读 artifacts 面板」升级为「可发起评测任务」。新路由默认复用 `tasks:read` / `tasks:write`，`GET /api/evaluation/summary` 的响应字段、顺序与语义完全不变；跑批复用 Phase 5 harness，因此任务化结果的指标、失败保留规则与 CLI 评测一致；默认内存存储，PostgreSQL 为可选后端。**

---

## 1. 阶段目标与范围

### 1.1 来源

`docs/upgrade/AUDIT_AND_PLAN.md` 的 Phase 6「安全加固 / Evaluation Center」交付项：

> Evaluation Center 任务化。

6.2–6.4 分别完成 Prompt Injection 防护、统一 PII 脱敏、限流 / 审计哈希链 / 敏感配置引用。6.5 处理评测侧的最后一项功能缺口：

- 页面只能展示 `artifacts/phase5/baseline_ablation_summary.json`，评测必须先在命令行跑完再刷新页面；
- 没有「一次评测」的对象，无法提交、轮询进度、查看失败案例或保留历史；
- 评测跑批会消耗模型预算与数据库连接，需要一个受控、可审计的入口，而不是把脚本挂到 HTTP 上。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 运行存储 | `src/evaluation/run_store.py`：内存 / PostgreSQL 双后端，`get_run_store` / `reset_run_store` |
| 后台执行 | `src/evaluation/run_executor.py`：daemon 线程、串行锁、进度落库、单任务失败不中断 |
| API | `GET /api/evaluation/systems`、`POST/GET /api/evaluation/runs`、`GET /api/evaluation/runs/{id}`、`GET /api/evaluation/runs/{id}/cases` |
| 持久化 | `evaluation_runs` / `evaluation_cases`；迁移 `0011_evaluation_runs` |
| 复用 | `scripts/run_enterprise_eval.py` 新增公开 `make_task_predictor()`，`run_system` 改为调用它（行为不变） |
| 配置 | `persistence.evaluation_store`、`evaluation.run_*`、`.env.example` |
| 前端 | `api/evaluation.ts`、`types` 新类型、`EvaluationView.vue` 评测任务面板（提交 / 轮询 / 指标 / 失败案例） |
| 测试 | 16 条新单测；全量 1079 条单测；80 条真实 PostgreSQL 集成 |

### 1.3 本阶段明确不做

- 不改变 `GET /api/evaluation/summary` 的响应结构、字段名与读取路径。
- 不接受调用方传入 dataset 路径：路径只来自服务端配置，避免把评测接口变成任意文件读取。
- 不新增权限码：沿用 `tasks:read` / `tasks:write`，不改 RBAC seed 与既有断言。
- 不做分布式任务队列 / 多实例调度：单进程 daemon 线程 + 全局锁足够覆盖当前部署。
- 不修改 LangGraph 图结构、路由策略、验证引擎与 Phase 5 指标实现。
- 不把 Phase 5 artifacts 写回仓库（仍由脚本生成、仍被 gitignore）。

---

## 2. 现状与缺口

| 能力 | 6.4 结束时 | 缺口 |
| --- | --- | --- |
| 评测数据 | `GET /api/evaluation/summary` 读取 artifacts | 只能读，不能发起 |
| 评测执行 | `scripts/run_enterprise_eval.py`（CLI） | 与 API / 页面无连接，无法轮询进度 |
| 评测结果 | 单文件 JSON（整批覆盖） | 没有 run 对象、没有历史、没有按任务查询 |
| 失败分析 | CLI 输出 + 报告 | 页面无法按任务查看失败分类与错误 |
| 持久化 | 任务 / 报告 / 审计 / 工作流 / Trace | 评测 run 无表 |

关键判断：

- **任务化不等于重写评测。** Phase 5 harness 已经定义了「系统 → 逐任务预测 → 指标」的完整语义；6.5 只增加一层受控的调度与持久化，避免出现两套口径。
- **run 必须是可观察对象。** 如果 `POST` 同步跑完整批，HTTP 请求会超时，页面也无法展示中间进度；因此创建即返回 `queued`，执行在后台线程。
- **失败必须留在分母里。** Phase 5 的核心约束是失败任务不被丢弃；任务化路径必须继续满足，单任务异常记为 `executor_error` 并照常评分。
- **默认不引入数据库依赖。** 与 1.2 / 1.4 相同：`memory` 为默认，`postgres` 需显式开启且数据库已配置。

---

## 3. 设计选择（运行模型与存储）

### 3.1 创建即返回，后台执行

- `POST /api/evaluation/runs` 只做校验、落 `queued` 行、提交线程，然后返回 `201`。
- 线程持有进程级 `_RUN_LOCK`，同一进程内评测串行执行，避免两个跑批同时抢模型 / 数据库连接。
- 线程为 `daemon`，进程退出时不阻塞；未完成的 run 在下次查询时仍显示 `queued` / `running`，由运维决定是否重跑。

### 3.2 两种存储后端

| 后端 | 行为 |
| --- | --- |
| `memory`（默认） | 进程内线程安全字典，run 数按 `evaluation.run_keep` 上限淘汰；无需数据库 |
| `postgres` | `evaluation_runs` / `evaluation_cases` 两表；数据库未配置时告警并回退内存 |

与 1.2 / 1.4 的 `task_store` / `report_store` 保持一致：读路径优先 PostgreSQL，写路径双写由仓储封装；评测没有内存与数据库双写需求（run 是新建对象），因此只做后端选择。

### 3.3 记录形状

仓储向路由与执行器返回**已解码的 plain dict**：

- run：`id / seq / department_id / system / kind / dataset / status / offline / task_limit / total_tasks / completed_tasks / failed_tasks / summary / error / requested_by / created_at / started_at / completed_at`
- case：`id / seq / run_id / case_index / task_id / task_type / difficulty / success / route_correct / tool_f1 / answer_exact / any_error / latency_ms / failure_categories / expected / predicted / errors / created_at`

`summary / failure_categories / expected / predicted / errors` 在 PostgreSQL 中是 JSON 文本，在内存后端是 Python 对象；解码 / 编码由仓储统一处理，调用方不需要感知后端。

### 3.4 裁剪

- 内存：创建 run 时按 `seq` 淘汰最旧，删除其 cases。
- PostgreSQL：`prune(max_runs)` 找到第 `max_runs` 新的 `seq` 作为 cutoff，删除更旧的行；cases 通过 `ON DELETE CASCADE` 一起清理。

---

## 4. 设计选择（执行器与指标复用）

### 4.1 复用 Phase 5 harness

`scripts/run_enterprise_eval.py` 新增：

```python
def make_task_predictor(config: SystemConfig, force_offline: bool) -> Callable:
    ...
```

它把「系统配置 → 每任务预测函数」的构造抽出来（LLM-only / 静态工具 / 图流水线三条路径）。`run_system` 改为先构造 predictor 再逐任务调用，输出与 6.5 之前完全一致。执行器只依赖这个公开函数，不复制任何评测逻辑。

### 4.2 进度写入

- `total <= 25`：每个任务后 flush 一次；
- `total > 25`：每 5 个任务 flush 一次；
- 每次 flush 同时更新 `completed_tasks` / `failed_tasks`，因此 `GET /runs/{id}` 能显示真实进度而不是 0 / 100 两态。

### 4.3 失败语义

| 场景 | 处理 |
| --- | --- |
| 单个任务预测抛异常 | 记录 `executor_error`，`any_error=true`，照常 `score_task` 并入库 |
| dataset 无法读取 | run `failed`，`error="dataset could not be loaded: …"` |
| dataset 为空 | run `failed`，`error="dataset has no tasks: <path>"` |
| 执行器整体崩溃 | run `failed`，`error="<Type>: <message>"`（截断 2000 字符） |

所有失败都保留 run 行，便于页面与审计追溯。

### 4.4 离线模式

- `offline=true` 时，执行期间设置 `LLM_FORCE_OFFLINE=1`，结束后恢复原值（包括原本不存在时删除）。
- 默认值来自 `evaluation.run_offline`（默认 `true`）：没有在线模型的部署也能真实跑通图流水线，报告会明确标注离线确定性模式。

### 4.5 数据集解析

- API 只接受 `system` / `limit` / `offline` 三个字段；
- 路径来自 `evaluation.run_dataset_path`，相对路径按项目根解析；
- 执行器只使用 run 行上已存的 `dataset`，不重新接受外部输入。

---

## 5. 设计选择（API 契约与权限）

### 5.1 路由

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/evaluation/summary` | 无（保持旧行为） | Phase 5 artifacts，字段不变 |
| `GET` | `/api/evaluation/systems` | `tasks:read` | 可运行的 Phase 5 系统 |
| `POST` | `/api/evaluation/runs` | `tasks:write` | 创建并排队一次 run，`201` |
| `GET` | `/api/evaluation/runs` | `tasks:read` | 历史，倒序，`limit/offset/status` |
| `GET` | `/api/evaluation/runs/{id}` | `tasks:read` | 详情 + 最近 20 条失败案例 |
| `GET` | `/api/evaluation/runs/{id}/cases` | `tasks:read` | 分页 per-task 结果，`failed_only` |

### 5.2 复用权限码

`tasks:read` / `tasks:write` 已存在于 `DEFAULT_PERMISSIONS`，`employee` 角色即可提交与查看。新增权限码会改变 RBAC seed 计数（`permissions: 5`）并破坏既有断言，因此本阶段不新增。

### 5.3 部门隔离

- run 写入时通过 `department_for_write(user)` 记录 `department_id`；
- 列表 / 详情 / cases 使用 `DataScope.for_user`，部门用户只能看到本部门（未归属部门的数据默认不可见），管理员 / `data:read_all` 可跨部门；
- 不可见的 run 统一返回 `404`（不泄露存在性）。

### 5.4 限制与校验

- `limit` 夹在 `1 .. evaluation.run_max_limit`（默认 500）；
- 未知 system → `400`，且不会创建 run / 不会提交线程；
- dataset 不存在 → `400`；
- 列表与 cases 设置 `X-Total-Count`，响应体同时包含 `total`，便于前端分页。

### 5.5 兼容性

- `summary` 路由未改动：字段集合仍为 `baselines / ablations / verification / available / report_path / report_excerpt`。
- 新路由全部挂在 `/api/evaluation` 下，不改变既有 chat / tasks / audit / trace 契约。
- 新响应模型只出现在新路径上；旧客户端不受影响。

---

## 6. 模块 API

### 6.1 `src/evaluation/run_store.py`

| 名称 | 作用 |
| --- | --- |
| `EvaluationRunStore` | Protocol：run / case 的创建、更新、查询、计数、裁剪 |
| `InMemoryEvaluationRunStore` | 线程安全内存实现，支持 `clear()`（测试） |
| `PostgresEvaluationRunStore` | SQLAlchemy 实现，JSON 字段自动编解码 |
| `get_run_store()` | 按 `persistence.evaluation_store` 返回后端；配置缺失 / 未配置时回退内存并告警一次 |
| `reset_run_store()` | 测试 / 优雅关闭时丢弃进程内单例 |

### 6.2 `src/evaluation/run_executor.py`

| 名称 | 作用 |
| --- | --- |
| `make_predictor(system, *, offline)` | 惰性构造 Phase 5 predictor（避免 API 启动即加载模型） |
| `execute_run(run_id, *, store=None, predictor=None)` | 同步执行一个 run；`predictor` 可注入（单测） |
| `submit_run(run_id)` | 在 daemon 线程执行并返回线程对象 |

### 6.3 `src/api/routes/evaluation.py`

| 名称 | 作用 |
| --- | --- |
| `EvaluationRunCreate` | `system / limit / offline`，无 dataset 字段 |
| `EvaluationRunOut` | run 投影，含计算字段 `progress` |
| `EvaluationRunDetail` | 详情，含 `failure_count` / `failures` |
| `EvaluationCaseOut` / `EvaluationCaseList` | per-task 结果与分页 |
| `EvaluationSystemOut` | 系统名 / 类型 / 描述 |

### 6.4 `scripts/run_enterprise_eval.py`

新增 `make_task_predictor(config, force_offline)`；`run_system` 变为「构造 predictor → 逐任务预测 → 评分 → 汇总」，CLI 输出不变。

---

## 7. 接入点与改动

| 文件 | 改动 |
| --- | --- |
| `src/core/config_loader.py` | `PersistenceSettings.evaluation_store`；新增 `EvaluationSettings` 与 `Settings.evaluation` |
| `config/settings.yaml` | `persistence.evaluation_store`；`evaluation.run_*` 六项 |
| `.env.example` | `EVALUATION_STORE_BACKEND=memory` |
| `src/db/models.py` | `EvaluationRunRecord` / `EvaluationCaseRecord`；更新模块说明与 `__all__` |
| `alembic/versions/0011_evaluation_runs.py` | 两表 + 索引 + `ON DELETE CASCADE` / `SET NULL`，可降级 |
| `src/evaluation/run_store.py` | 新模块：双后端仓储与工厂 |
| `src/evaluation/run_executor.py` | 新模块：后台执行、进度、失败与离线环境处理 |
| `src/api/routes/evaluation.py` | summary 保持原样；新增 systems / runs / cases 路由与模型 |
| `scripts/run_enterprise_eval.py` | 抽出 `make_task_predictor`，`run_system` 复用 |
| `src/frontend/Vue3/src/api/evaluation.ts` | runs / systems / cases 客户端 |
| `src/frontend/Vue3/src/types/index.ts` | `EvaluationSystem` / `EvaluationRun` / `EvaluationCase` 等类型 |
| `src/frontend/Vue3/src/views/evaluation/EvaluationView.vue` | 评测任务面板：提交、轮询、指标卡、失败案例表 |
| `tests/unit/test_evaluation_runs.py` | 16 条：仓储、执行器、API 契约 |
| `tests/integration/test_evaluation_runs.py` | 7 条：迁移、PostgreSQL 仓储、执行器、路由、真实 Phase 5 smoke |

### 7.1 兼容性检查

- 既有 1063 条单测全部保留并通过；新增 16 条只覆盖新路径。
- `scripts/run_enterprise_eval.py` 的 CLI 参数、产物文件名与字段不变。
- `create_app()` 的模块级实例仍保留（生产入口依赖），新路由随 `create_app()` 注册。
- 前端新增面板不替换原有基线 / 消融 / 验证 / 报告展示；`summary` 不可用时评测任务仍可使用。

---

## 8. 配置

```yaml
persistence:
  evaluation_store: ${EVALUATION_STORE_BACKEND:-memory}

evaluation:
  # --- Evaluation Center runs (Phase 6.5) ---
  run_dataset_path: ${EVAL_RUN_DATASET_PATH:-data/eval/enterprise_tasks.jsonl}
  run_default_system: ${EVAL_RUN_DEFAULT_SYSTEM:-A_full}
  run_default_limit: ${EVAL_RUN_DEFAULT_LIMIT:-25}
  run_max_limit: ${EVAL_RUN_MAX_LIMIT:-500}
  run_offline: ${EVAL_RUN_OFFLINE:-true}
  run_keep: ${EVAL_RUN_KEEP:-100}       # 内存上限 / PostgreSQL 裁剪预算
```

说明：

- `run_dataset_path` 只读服务端配置；调用方不能覆盖。
- `run_default_limit` 会被规范化为 ≥ 1；`run_max_limit` 至少等于默认值。
- `run_keep` 同时约束内存 run 数与 PostgreSQL 保留行数。
- `run_offline=true` 时执行器临时设置 `LLM_FORCE_OFFLINE=1` 并在结束时恢复。

---

## 9. 行为样例

### 9.1 创建

```http
POST /api/evaluation/runs
{"system": "A_full", "limit": 25, "offline": true}
```

```json
{
  "id": "5f1c…",
  "system": "A_full",
  "kind": "system",
  "dataset": "data/eval/enterprise_tasks.jsonl",
  "status": "queued",
  "offline": true,
  "task_limit": 25,
  "total_tasks": 0,
  "completed_tasks": 0,
  "failed_tasks": 0,
  "progress": 0.0,
  "summary": {},
  "error": null,
  "requested_by": "alice",
  "created_at": "2026-12-15T06:00:00Z",
  "started_at": null,
  "completed_at": null
}
```

### 9.2 进度与完成

| 查询时机 | 典型响应 |
| --- | --- |
| 执行中 | `status="running"`，`total_tasks=25`，`completed_tasks` 递增，`progress=0.4` |
| 完成 | `status="completed"`，`completed_tasks=25`，`summary.overall.task_success_rate=…` |
| 数据集缺失 | `status="failed"`，`error="dataset could not be loaded: …"` |
| 全部成功但少数任务异常 | `status="completed"`，`failed_tasks>0`，案例 `failure_categories=["executor_error"]` |

### 9.3 失败案例

```http
GET /api/evaluation/runs/{id}/cases?failed_only=true&limit=50
```

返回 `items` / `total` / `failed_only`，其中 `expected` / `predicted` 已经过 PII 脱敏；`errors` 保留异常类型与消息，便于定位。

### 9.4 权限

| 调用者 | 结果 |
| --- | --- |
| 匿名（`auth.mode=off/optional`） | 保持旧行为：允许 |
| `employee` | 可创建、只能看本部门 run |
| `auditor` | 只有 `tasks:read`：可看，不能创建 |
| 部门用户访问他部门 run | `404` |
| 管理员 / `data:read_all` | 可跨部门 |

---

## 10. 安全与隐私

- **不新增文件读取面**：dataset 路径只来自服务端配置；API 不接受路径参数。
- **不新增凭据面**：评测使用既有 LLM / 数据库配置，不引入新的明文密码；离线模式默认开启。
- **PII**：案例的 `expected` / `predicted` / `errors` 在写入前经过 `redact_value`（6.3 策略），读取时再次脱敏，避免旧数据绕过策略。
- **部门隔离**：run 带 `department_id`，列表 / 详情 / cases 均按 `DataScope` 过滤；不可见返回 404。
- **资源约束**：`run_max_limit` 限制单次任务数；进程级锁串行执行；内存后端有行数上限，PostgreSQL 有裁剪。
- **错误信息**：run 的 `error` 截断到 2000 字符，不包含数据集全文或模型输入。
- **不泄露存在性**：未知 run 与无权访问统一 `404`。

---

## 11. 已知限制

- **单进程执行**：daemon 线程 + 进程内锁，多 worker / 多实例会各自执行、无法全局串行；需要集群调度时应迁移到任务队列。
- **进程重启会中断运行中的 run**：没有断点续跑，重启后行保持 `running`，需要人工重提或清理。
- **`run_offline=false` 需要可用的在线模型**：否则每个任务都会记录错误并拉低成功率；页面默认离线确定性模式。
- **结果只保留聚合与 per-task 摘要**：不保存完整预测正文（仅 redacted `expected/predicted`），无法从数据库重放模型调用。
- **PostgreSQL 后端依赖 `evaluation_cases.run_id` 外键级联**：手工改库时需遵守约束。
- **前端轮询为 3 秒间隔**：只在一个 run 处于 `queued/running` 时启动，完成后自动停止；未做 SSE 推送。
- **未做鉴权粒度的评测配额**：限流（6.4）默认关闭，评测接口自身没有次数配额，依赖部署方的网关 / 用户管理。
- 真实 MinIO / Milvus 的本地集成限制与 6.1–6.4 相同，不影响本阶段交付。

---

## 12. 结论与交付清单

Phase 6.5 把 Evaluation Center 从「读 artifacts」推进到「发起任务 → 轮询进度 → 查看指标与失败案例」。实现上刻意复用 Phase 5 harness 与既有权限 / 部门隔离 / PII 策略，新增的只是调度层与持久化层，因此 CLI 评测与 API 评测不会产生两套口径。

验证结果：

```text
python -m ruff check src tests alembic scripts
All checks passed!

python -m pytest tests/unit -q
1079 passed, 1 warning

# 真实 PostgreSQL（eae-postgres / eae_test）
python -m pytest <8 个集成文件> -q
80 passed, 2 warnings

python -m alembic check
No new upgrade operations detected.

alembic downgrade 0010_audit_hash_chain → 两表消失
alembic upgrade head → 两表恢复
```

交付清单：

- [x] `evaluation_runs` / `evaluation_cases`、迁移 `0011`、可降级
- [x] 内存 / PostgreSQL 双后端仓储、工厂与裁剪
- [x] 后台执行器：串行锁、进度、失败保留、离线环境恢复
- [x] `POST/GET /api/evaluation/runs`、详情、cases、systems
- [x] `summary` 契约不变；复用 `tasks:read` / `tasks:write`
- [x] Vue3 评测任务面板：提交、轮询、指标卡、失败案例
- [x] 16 条新单测；全量 1079 条通过；前端 type-check / 51 条 vitest / 构建通过
- [x] 80 条真实 PostgreSQL 集成通过；迁移升级 / 降级验证；`alembic check` 无漂移
- [x] 本报告与 README 更新
