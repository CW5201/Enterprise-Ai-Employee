# Phase 1.1 PostgreSQL 基础设施建设交付报告

- 交付日期：2026-12-07
- 交付范围：企业级 PostgreSQL 连接管理、Session / 事务生命周期、Alembic 迁移基线、配置管理、健康检查
- 明确不包含：Task Repository、Report Repository、内存数据迁移、Redis、MinIO、MCP、Skill、Workflow、Approval、RBAC
- 基线提交：`bcde2bb`（`feat: Phase 0.6 natural-language KG routing`）
- 工作分支：`main`
- 结论先行：**PostgreSQL 基础设施已在真实 PostgreSQL 16.16 上完成建库、迁移升级 / 回退 / 重复升级 / 模型一致性校验、连接成功 / 失败、Session 生命周期、事务提交 / 回滚、`/health` 契约验证。本阶段只建立技术基线（`system_metadata`），没有创建任何业务表，也没有迁移内存数据。**

---

## 1. 当前数据库架构审计

### 1.1 审计前的现状

| 项 | 审计结果 |
| --- | --- |
| 业务分析库 | DuckDB（`data/runtime/wwi.duckdb`），只读查询，已存在 |
| 图谱库 | Neo4j，Phase 0.6 已接入 |
| 向量库 | Milvus（不可用时降级为内存 fake 后端） |
| 关系型数据库 | **不存在**；Task / Report 数据存在于进程内存 |
| ORM / 迁移工具 | 环境中已安装 SQLAlchemy 2.0.54、Alembic 1.20.0、psycopg 3.3.5，但项目未使用 |
| 配置管理 | `config/settings.yaml` + `${ENV:-default}` 占位符 + `src/core/config_loader.py` |
| 健康检查 | `src/api/main.py` 的 `GET /health`，字段为 `status / llm / embedding / milvus / milvus_details / database` |
| Docker Compose | `docker/docker-compose.yml` 为 Phase 7 预留的空实现，本阶段未修改 |
| Git 工作区 | 实施前干净，HEAD `bcde2bb` |

### 1.2 审计结论

- 现有系统是「DuckDB + Milvus + Neo4j」的只读分析型架构，缺少面向任务与报告的关系型持久层。
- 因此 Phase 1.1 不需要改造现有存储，只需新增独立的 PostgreSQL 基础设施，并与现有 `/health` 契约并存。
- 现有配置加载器已支持环境变量占位符，适合扩展 `database` 段，不需要引入新的配置框架。

---

## 2. PostgreSQL 设计

### 2.1 设计原则

1. **只建基础设施，不建业务表**：本阶段唯一的表是技术表 `system_metadata`，用于验证迁移与事务；Task / Report 表留到 Phase 1.2。
2. **同步栈**：现有节点、FastAPI 路由和 DuckDB 访问均为同步风格，因此采用 SQLAlchemy 2.x 同步 Engine + psycopg 3，不引入 async 生态。
3. **懒连接**：导入模块和启动 API 时不连接数据库；只有显式健康检查或未来 Repository 使用时才建立连接。
4. **单一事务边界**：`Database.session_scope()` 是唯一推荐的事务入口，成功 `commit`、异常 `rollback`、始终 `close`。
5. **默认关闭**：`POSTGRES_ENABLED` 默认 `false`，未启用的部署启动更快，`/health` 返回 `not configured`。
6. **密码不落盘**：密码只从环境变量读取；YAML、日志、错误信息、报告中都不出现真实密码。

### 2.2 分层职责

```
src/db/config.py    DSN 构造 / 校验 / 密码掩码
src/db/base.py      统一 Base + 约束命名规范
src/db/models.py    技术表 SystemMetadata
src/db/database.py  Engine / Session / 事务 / 健康检查 / 单例
src/db/__init__.py  对外统一导出
alembic/            迁移环境与版本
```

### 2.3 技术表 `system_metadata`

| 列 | 类型 | 约束 |
| --- | --- | --- |
| `key` | `VARCHAR(128)` | 主键 |
| `value` | `TEXT` | `NOT NULL`，默认 `''` |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL`，默认 `now()` |

该表不承载业务语义，只用于证明 DDL、提交、回滚与迁移链路真实可用。

---

## 3. SQLAlchemy 配置

### 3.1 Engine

| 配置 | 值 | 说明 |
| --- | --- | --- |
| 驱动 | `postgresql+psycopg` | psycopg 3 |
| `pool_pre_ping` | `true`（可配） | 取连接前探活，避免陈旧连接 |
| `pool_size` | `5`（可配） | 常驻连接数 |
| `max_overflow` | `5`（可配） | 峰值额外连接数 |
| `pool_timeout` | `30s`（可配） | 等待连接超时 |
| `pool_recycle` | `1800s`（可配） | 避免长连接被数据库回收 |
| `connect_timeout` | `5s`（可配） | 驱动级连接超时 |
| `echo` | `false`（可配） | 默认不打印 SQL |

Engine 在 `Database.__init__` 中创建，但 `create_engine()` 本身不建立网络连接，因此导入和启动阶段不会因数据库不可达而失败。

### 3.2 Session

- `sessionmaker(autoflush=False, expire_on_commit=False)`
- `Database.session()`：调用方自行管理生命周期
- `Database.session_scope()`：上下文管理器，成功提交、异常回滚、最终关闭
- 模块级 `src.db.session_scope()`：基于进程单例的便捷入口，供后续 Repository 使用

### 3.3 单例与测试隔离

- `get_database(settings)`：按配置返回进程级 Engine，配置变化时自动重建
- `reset_database()`：释放连接池并清空单例，测试切换环境变量时使用
- 所有测试通过 `reset_database()` + 独立 `Database` 实例隔离

### 3.4 安全处理

- `DATABASE_URL` 优先于离散 `POSTGRES_*` 字段
- 非 PostgreSQL DSN（SQLite / MySQL / DuckDB）直接抛 `ConfigError`，禁止静默降级
- `postgres://` 自动规范化为 `postgresql+psycopg://`
- 密码由 SQLAlchemy `URL` 负责编码，含 `@ / : %` 的密码不会破坏 DSN
- 错误信息统一经 `_safe_error()` 掩码，离散密码与 URL 内嵌密码都会替换为 `***`

---

## 4. Alembic 迁移设计

### 4.1 目录结构

```
alembic.ini
alembic/env.py
alembic/script.py.mako
alembic/versions/0001_initial_infrastructure.py
```

### 4.2 设计要点

1. **连接信息不写入 `alembic.ini`**：`sqlalchemy.url` 留空，`env.py` 复用应用同一套 `DatabaseSettings`。
2. **模型元数据完整**：`env.py` 导入 `src.db.models`，保证 `target_metadata` 包含所有已映射表，`alembic check` 才有意义。
3. **在线 / 离线模式**：支持普通迁移和 `--sql` 离线生成。
4. **测试注入连接**：支持通过 `config.attributes["connection"]` 注入外部连接。
5. **初始 revision**：`0001_initial_infrastructure` 创建 `system_metadata`；`downgrade` 删除该表，但保留 `alembic_version` 迁移记录表（Alembic 自身行为）。
6. **禁止直接改生产结构**：所有表结构变更必须通过 revision 完成；本阶段没有在代码里执行 `create_all()`。

### 4.3 迁移命令

```powershell
python -m alembic upgrade head
python -m alembic current
python -m alembic check
python -m alembic downgrade base
```

真实执行结果见第 9 节。

---

## 5. 环境变量配置

### 5.1 新增变量（`.env.example`）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `POSTGRES_ENABLED` | `false` | 是否启用 PostgreSQL 健康检查 |
| `DATABASE_URL` | 空 | 完整 DSN，优先级最高 |
| `POSTGRES_HOST` | `localhost` | 主机 |
| `POSTGRES_PORT` | `5432` | 端口 |
| `POSTGRES_DB` | `eae` | 数据库名 |
| `POSTGRES_USER` | `eae` | 用户 |
| `POSTGRES_PASSWORD` | 空 | 密码，仅从环境读取 |
| `POSTGRES_POOL_SIZE` | `5` | 连接池常驻连接数 |
| `POSTGRES_MAX_OVERFLOW` | `5` | 连接池溢出数 |
| `POSTGRES_POOL_TIMEOUT_SECONDS` | `30` | 取连接超时 |
| `POSTGRES_POOL_RECYCLE_SECONDS` | `1800` | 连接回收周期 |
| `POSTGRES_POOL_PRE_PING` | `true` | 取连接前探活 |
| `POSTGRES_CONNECT_TIMEOUT_SECONDS` | `5` | 驱动连接超时 |
| `POSTGRES_ECHO` | `false` | 是否输出 SQL |

### 5.2 `config/settings.yaml`

新增 `database` 段，全部字段通过 `${VAR:-default}` 引用环境变量。YAML 中不出现真实密码，仓库中也没有提交任何 `.env`。

### 5.3 兼容性

- 现有 `app / llm / milvus / rag / duckdb / neo4j / routing / verification / analysis` 配置段未改动。
- `Settings` 仅新增 `database` 字段，默认值可独立构造，旧测试不受影响。
- `get_settings()` 仍然每次读取 YAML + 环境变量，没有引入缓存导致的测试串扰。

---

## 6. 健康检查设计

### 6.1 新增字段

`GET /health` 在保留全部旧字段的前提下新增：

```json
{
  "status": "ok",
  "llm": "...",
  "embedding": "...",
  "milvus": "...",
  "milvus_details": {},
  "database": "...",
  "postgres": "ok",
  "postgres_details": {
    "ok": true,
    "configured": true,
    "status": "ok",
    "latency_ms": 1.23,
    "driver": "psycopg",
    "database": "eae_test"
  }
}
```

### 6.2 状态映射

| 场景 | `postgres` | `postgres_details.status` | 整体 `status` |
| --- | --- | --- | --- |
| 未启用（默认） | `not configured` | `not_configured` | 不受影响 |
| 已配置且连接成功 | `ok` | `ok` | `ok`（其他组件正常时） |
| 已配置但连接失败 | `offline: <error>` | `error` | `degraded` |
| 配置本身异常 | `error: <error>` | — | `degraded` |

### 6.3 不阻塞启动

- 未启用时 `database_health()` 直接返回，不创建 Engine、不发起连接。实测耗时约 **14.5 ms**（含配置读取）。
- Engine 创建是懒连接，即使配置了不可达地址，API 仍可正常启动。
- PostgreSQL 检查与 LLM / Embedding / Milvus / DuckDB 检查相互独立，任一失败不会中断其他检查。
- 错误文本统一掩码密码，不会出现在 `/health` 响应中。

---

## 7. 新增与修改文件

### 7.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/db/__init__.py` | PostgreSQL 基础设施统一导出 |
| `src/db/config.py` | DSN 构造、校验、密码掩码、连接参数 |
| `src/db/base.py` | 统一 `Base` 与约束命名规范 |
| `src/db/models.py` | 技术表 `SystemMetadata` |
| `src/db/database.py` | Engine / Session / 事务 / 健康检查 / 单例 |
| `alembic.ini` | Alembic 配置（不存 DSN） |
| `alembic/env.py` | 迁移环境 |
| `alembic/script.py.mako` | 迁移脚本模板 |
| `alembic/versions/0001_initial_infrastructure.py` | 初始迁移 |
| `tests/unit/test_db_config.py` | 配置与懒连接单测（20 条） |
| `tests/integration/test_postgres_infra.py` | 真实 PostgreSQL 集成测试（9 条） |
| `docs/upgrade/PHASE1_1_REPORT.md` | 本报告 |

### 7.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/core/config_loader.py` | 新增 `DatabaseSettings`、布尔解析、`Settings.database`、导出 |
| `src/core/exceptions.py` | 新增 `DatabaseError` |
| `src/api/main.py` | `/health` 新增 `postgres` / `postgres_details`，旧字段不变 |
| `config/settings.yaml` | 新增 `database` 段 |
| `.env.example` | 新增 `POSTGRES_*` / `DATABASE_URL` |
| `requirements.txt` | 新增 `sqlalchemy` / `alembic` / `psycopg[binary]` |
| `pyproject.toml` | 同步运行时依赖 |
| `requirements.lock` | 补充 `SQLAlchemy` / `alembic` / `psycopg` / `psycopg-binary` / `greenlet` / `Mako` |

### 7.3 未修改

- `docker/docker-compose.yml`：本阶段未新增 PostgreSQL 服务定义，真实验证使用临时容器。
- 现有 API URL、响应结构、SSE 语义、LangGraph 执行架构均未改动。

---

## 8. 测试结果

### 8.1 单元测试

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**635 passed**（Phase 0.6 基线 615 条 + 本阶段新增 20 条），1 条第三方 LangGraph 弃用警告。

新增单测覆盖：

- 离散字段构造 `postgresql+psycopg` URL
- `DATABASE_URL` 覆盖优先级
- `postgres://` 规范化
- 含特殊字符密码编码与掩码
- SQLite / MySQL / DuckDB DSN 拒绝
- 连接超时参数
- `configured` 判定
- 布尔值解析（true / 1 / yes / false / 0 / 空）
- 环境变量读取 `database` 段
- Engine 懒创建（关闭端口不抛异常）
- 未配置健康检查不连接
- 错误信息密码掩码

### 8.2 API / SSE 冒烟

```powershell
python -m pytest tests/unit/test_phase6_api_routes.py tests/unit/test_phase6_sse.py -q
```

结果：**31 passed**。现有 API 路由与 SSE 语义未受影响。

### 8.3 真实 PostgreSQL 集成

```powershell
$env:POSTGRES_INTEGRATION='1'
$env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'
$env:POSTGRES_USER='eae'
$env:POSTGRES_PASSWORD='<本地测试密码>'
$env:DATABASE_URL=''
python -m pytest tests/integration/test_postgres_infra.py -q
```

结果：**9 passed**。

覆盖：

1. 连接成功（`SELECT 1`、`driver == psycopg`、延迟）
2. 连接失败（真实连接关闭端口，返回 `error` 而非抛异常，密码不泄露）
3. Session 生命周期（事务结束、连接归还连接池）
4. 事务提交持久化
5. 异常回滚不落库
6. Alembic upgrade 创建基线且可重复执行
7. Alembic `check` 模型与 schema 一致
8. Alembic downgrade 删除 `system_metadata`
9. `/health` 返回 `postgres: ok` 且保留全部旧字段，整体 `status: ok`

### 8.4 静态检查

```powershell
python -m ruff check alembic src/db src/core/config_loader.py src/core/exceptions.py src/api/main.py tests/unit/test_db_config.py tests/integration/test_postgres_infra.py
```

结果：**All checks passed!**

---

## 9. 真实 PostgreSQL 验证

### 9.1 环境

| 项 | 值 |
| --- | --- |
| 部署方式 | Docker 临时容器 `eae-postgres` |
| 镜像 | `postgres:16-alpine` |
| PostgreSQL 版本 | `16.16` |
| 主机端口 | `55432` → 容器 `5432` |
| 数据库 | `eae`（开发）、`eae_test`（测试） |
| 用户 | `eae` |
| 密码 | 仅本地环境变量，不写入仓库 |

### 9.2 Alembic CLI 实测

```text
--- current ---
0001_initial_infrastructure (head)

--- upgrade head (repeat) ---
（无 upgrade 操作，重复迁移为 no-op）

--- downgrade base ---
INFO  [alembic.runtime.migration] Running downgrade 0001_initial_infrastructure -> , Baseline PostgreSQL infrastructure (Phase 1.1).

--- psql tables after downgrade ---
alembic_version

--- upgrade head ---
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_initial_infrastructure, Baseline PostgreSQL infrastructure (Phase 1.1).

--- psql tables after upgrade ---
alembic_version
system_metadata

--- version ---
0001_initial_infrastructure
```

`python -m alembic check` 结果：

```text
No new upgrade operations detected.
```

### 9.3 迁移行为结论

- `upgrade head` 首次创建 `system_metadata`，写入 revision `0001_initial_infrastructure`。
- 重复 `upgrade head` 不产生任何变更，符合幂等预期。
- `downgrade base` 删除 `system_metadata`，`alembic_version` 保留（Alembic 自身记录表）。
- 再次 `upgrade head` 可完整恢复。
- `alembic check` 未检测到模型与数据库结构差异。
- 所有迁移都在真实 PostgreSQL 16.16 上执行，**未使用 SQLite 替代**。

### 9.4 健康检查实测

未配置（默认）时：

```text
{'ok': False, 'configured': False, 'status': 'not_configured',
 'latency_ms': 0.0, 'database': 'eae'}
elapsed_ms 14.5
```

已配置且真实连通时（集成测试断言）：

```text
postgres == "ok"
postgres_details.ok == True
postgres_details.driver == "psycopg"
postgres_details.database == "eae_test"
status == "ok"
```

---

## 10. 兼容性验证

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 旧 `/health` 字段 | 集成测试断言 8 个字段均存在 | 通过 |
| API 路由 | `tests/unit/test_phase6_api_routes.py` | 31 条中通过 |
| SSE 语义 | `tests/unit/test_phase6_sse.py` | 通过 |
| 全量单测 | `tests/unit` | 635 passed |
| 现有配置字段 | `Settings` 仅新增 `database` 字段 | 通过 |
| LangGraph 架构 | 未修改节点、图、路由 | 未触碰 |
| Docker Compose | 未修改空实现 | 未触碰 |
| 依赖升级 | 仅新增数据库相关固定版本 | 未升级无关依赖 |
| 删除测试 | 未删除任何测试 | 通过 |

### 10.1 依赖版本

| 包 | 版本 |
| --- | --- |
| SQLAlchemy | `2.0.54` |
| Alembic | `1.20.0` |
| psycopg | `3.3.5` |
| psycopg-binary | `3.3.5` |
| greenlet | `3.5.1` |
| Mako | `1.4.1` |

---

## 11. 遗留问题

1. **未接入 `docker/docker-compose.yml`**：本阶段真实 PostgreSQL 使用临时 `docker run` 容器验证。Phase 7 部署时再把 PostgreSQL 服务写入 Compose，并补充持久化卷与健康探针。
2. **无业务表 / Repository**：`system_metadata` 仅用于基础设施验证；Task、Report 持久化按计划留到 Phase 1.2。
3. **未做连接池压力验证**：连接池参数已可配置并有基础测试，但未进行高并发压测。
4. **未做生产级迁移流水线**：目前提供 `upgrade / downgrade / check` 命令，尚未接入 CI 的迁移检查与发布门禁。
5. **健康检查的 LLM / Embedding 车道仍可能较慢**：这是既有行为（会尝试加载本地模型），与 PostgreSQL 检查无关；本阶段只保证 PostgreSQL 未配置时快速返回。
6. **容器生命周期**：`eae-postgres` 为本地临时容器，Docker Desktop 重启后可能需要重新启动；不影响代码与迁移定义。
7. **真实密码**：仅存在于本地环境变量，未写入仓库；部署时必须通过密钥管理系统注入。

---

## 12. 是否具备进入 Phase 1.2 的条件

### 12.1 结论

**具备进入 Phase 1.2 的条件。**

理由：

- 真实 PostgreSQL 连接、Session、事务提交 / 回滚均已验证。
- Alembic 基线可升级、可回退、可重复执行，模型与 schema 一致。
- 配置、依赖、健康检查、密码保护均已落地。
- 全量单测、真实数据库集成测试、API / SSE 冒烟、Ruff 全部通过。
- 本阶段没有触碰 LangGraph、API 契约、SSE 语义和无关依赖。

### 12.2 进入 Phase 1.2 前的建议

1. 先确定 Task / Report 表结构与索引，再新增 revision，避免在初版 revision 上反复修改。
2. 在 CI 中加入 `alembic check` 与真实 PostgreSQL 集成测试。
3. 将 PostgreSQL 服务写入 Compose，并增加持久化卷、健康探针与初始化脚本。
4. 继续遵守「密码只从环境 / 密钥系统读取」的约束。

### 12.3 停止点

本阶段到此停止。**不进入 Phase 1.2，不开发 Task / Report Repository，不迁移业务数据**，等待确认。
