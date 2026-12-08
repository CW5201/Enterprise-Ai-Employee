# Phase 1.5 Docker Compose 基础设施集成交付报告

- 交付日期：2026-12-08
- 交付范围：用 Docker Compose 提供 PostgreSQL 本地运行环境，补充本地启动与持久化启用说明
- 明确不包含：API / 前端容器化、Milvus / Neo4j / Redis / MinIO 实际启用、CI 配置
- 基线提交：`e85d753`（`feat: Phase 1.4 tool audit persistence`）
- 工作分支：`main`
- 结论先行：**`docker/docker-compose.yml` 已从占位文件升级为可运行的 PostgreSQL 服务定义；已用 Compose 真实启动 PostgreSQL 16、执行全量 Alembic 迁移并通过 26 条集成测试。应用默认行为不变。**

---

## 1. 阶段目标与范围

### 1.1 来源

审计方案 Phase 1 交付项：

> Docker Compose 增加 postgres/redis/minio（Milvus/Neo4j 保留）。

Phase 1.5 先落地 **PostgreSQL**，确保前四个阶段交付的持久化能力有可复现的本地运行环境。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| Compose 服务 | `postgres:16-alpine`，健康检查、持久化卷、主机端口 55432 |
| 启动文档 | README 增加「Phase 1 持久化基础设施（PostgreSQL，可选）」 |
| 忽略规则 | `data/postgres/` 等本地数据目录加入 `.gitignore` |
| 验证 | Compose 实际启动 + Alembic 全量迁移 + 26 条真实 PG 集成测试 |

### 1.3 本阶段明确不做

- 不启用 Redis / MinIO（应用中尚无消费方，保留注释占位）。
- 不新增 API / 前端 Dockerfile。
- 不修改任何业务代码、API 契约或测试逻辑。
- 不提交任何密码；密码仅从环境变量读取。

---

## 2. 原 Compose 文件审计

### 2.1 现状

`docker/docker-compose.yml` 原为 Phase 0 占位文件：

- `services: {}`，所有服务均被注释。
- 注释中说明 Milvus / Neo4j / API / 前端计划在 Phase 7 启用。

### 2.2 问题

- 持久化阶段（Phase 1.1–1.4）没有可复现的数据库启动方式，只能依赖手工创建容器。
- README 中任务 / 报告仍描述为“重启清空”，与 Phase 1.2 后的能力不一致。

---

## 3. Compose 设计

### 3.1 PostgreSQL 服务

```yaml
services:
  postgres:
    image: postgres:16-alpine
    container_name: eae-postgres
    restart: unless-stopped
    environment:
      POSTGRES_DB: ${POSTGRES_DB:-eae}
      POSTGRES_USER: ${POSTGRES_USER:-eae}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD in .env}
    ports:
      - "${POSTGRES_HOST_PORT:-55432}:5432"
    volumes:
      - ../data/postgres:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U $${POSTGRES_USER} -d $${POSTGRES_DB}"]
```

要点：

- **端口 55432**：避免与本机已有 PostgreSQL 的 5432 冲突，并与测试环境保持一致。
- **密码强制注入**：`${POSTGRES_PASSWORD:?...}` 在未设置时直接报错，不会使用弱默认密码。
- **健康检查**：Compose 能明确报告 `healthy`，便于脚本等待。
- **持久化卷**：数据写入 `data/postgres/`，该目录已被 `.gitignore` 排除。

### 3.2 未来服务

Redis / MinIO / API / 前端 / Milvus / Neo4j 仍以注释保留，并在文件头部注明“应用尚未消费”。这样既不虚构已完成的部署，也为后续阶段保留位置。

---

## 4. 配置与使用方式

### 4.1 启动步骤

```bash
cp .env.example .env
docker compose -f docker/docker-compose.yml up -d postgres
python -m alembic upgrade head
```

### 4.2 启用持久化

在本地 `.env` 中设置：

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

### 4.3 默认行为

- 不设置上述开关时，应用仍为纯内存模式。
- 不启动 Docker 也能运行现有单测与 API / SSE。
- 数据库不可用时读取回退内存，写入失败只记录日志。

---

## 5. README 更新

原说明：

> 报告与任务均存放于**进程内内存**，重启 API 后清空（Phase 6 的已知限制）。

更新后：

- 明确默认仍为内存，但启用 PostgreSQL 后可跨重启保留。
- 新增「Phase 1 持久化基础设施（PostgreSQL，可选）」小节：
  - Compose 启动命令
  - 迁移命令
  - 环境变量示例
  - Task / Report 查询参数与 `X-Total-Count`
  - `/api/audit` 审计入口
  - 数据库故障回退行为
  - 审计接口尚无 RBAC 的安全提示

---

## 6. 改动清单

| 文件 | 改动 |
| --- | --- |
| `docker/docker-compose.yml` | 启用 PostgreSQL 服务、健康检查、持久化卷；未来服务注释保留 |
| `README.md` | 新增持久化启动说明，修正“重启清空”的旧描述 |
| `.gitignore` | 新增 `data/postgres/`、`data/redis/`、`data/minio/` |
| `docs/upgrade/PHASE1_5_REPORT.md` | 本报告 |

未修改任何 `src/` 代码、测试或 Alembic 迁移。

---

## 7. 验证结果

### 7.1 Compose 配置校验

```bash
POSTGRES_PASSWORD=... docker compose -f docker/docker-compose.yml config
```

结果：配置解析成功，解析出：

```text
name: enterprise-ai-employee
services:
  postgres:
    image: postgres:16-alpine
    container_name: eae-postgres
    ports: 55432 -> 5432
    volume: ../data/postgres -> /var/lib/postgresql/data
    healthcheck: pg_isready
```

### 7.2 Compose 实际启动

```bash
docker compose -f docker/docker-compose.yml up -d postgres
```

结果：

```text
NAME           IMAGE                STATUS                    PORTS
eae-postgres   postgres:16-alpine   Up (healthy)              0.0.0.0:55432->5432/tcp
```

### 7.3 Alembic 全量迁移（全新数据卷）

```text
Running upgrade  -> 0001_initial_infrastructure
Running upgrade 0001_initial_infrastructure -> 0002_task_report_persistence
Running upgrade 0002_task_report_persistence -> 0003_tool_audit_persistence
0003_tool_audit_persistence (head)
```

### 7.4 真实 PostgreSQL 集成测试

```powershell
$env:POSTGRES_INTEGRATION='1'
$env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'
$env:POSTGRES_USER='eae'
$env:POSTGRES_PASSWORD='<本地测试密码>'
python -m pytest tests/integration/test_postgres_infra.py tests/integration/test_task_report_persistence.py -q
```

结果：**26 passed**。

### 7.5 回归测试

```powershell
python -m pytest tests/unit -q
python -m pytest tests/unit/test_phase6_api_routes.py tests/unit/test_phase6_sse.py tests/unit/test_phase6_stream_evidence.py -q
```

结果：

- 单元测试：**666 passed**
- API / SSE 冒烟：**43 passed**

### 7.6 静态检查

```powershell
python -m ruff check src tests
```

结果：**All checks passed!**

---

## 8. 安全与合规核对

| 项 | 结果 |
| --- | --- |
| 密码是否写入仓库 | 否；仅 `${POSTGRES_PASSWORD}` 环境变量 |
| 未设置密码时行为 | Compose 直接报错，不使用默认密码 |
| 数据目录是否忽略 | `data/postgres/` 已加入 `.gitignore` |
| 是否提交 `.env` | 否，`.env*` 已被忽略，仅保留 `.env.example` |
| 是否改变默认内存行为 | 否 |
| 是否新增依赖 | 否 |

---

## 9. 兼容性核对

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 现有 API / SSE | 43 条冒烟 | 通过 |
| 单元测试 | 666 条 | 通过 |
| 真实 PG 集成 | 26 条 | 通过 |
| Alembic 迁移 | 全量 upgrade | 通过 |
| 业务代码 | 未修改 | 通过 |
| 默认配置 | 未修改 | 通过 |

---

## 10. 遗留问题与限制

1. **仅启用 PostgreSQL**：Redis / MinIO 尚未启用，因为应用还没有消费方；启用前应先完成对应后端实现。
2. **无 API / 前端镜像**：`Dockerfile.api` 与前端镜像仍属 Phase 7。
3. **无 CI**：Compose 启动、迁移和测试尚未接入 CI。
4. **单节点**：Compose 只提供单实例 PostgreSQL；多实例部署、备份、连接池调优未涉及。
5. **本地数据卷**：`data/postgres/` 为本地目录，未做定期备份或迁移策略。
6. **端口固定 55432**：可通过 `POSTGRES_HOST_PORT` 覆盖，但文档默认值与测试环境一致。
7. **容器名固定**：`container_name: eae-postgres` 与历史手工容器同名，已有同名容器时需先删除或改名。
8. **生产安全**：Compose 面向本地开发，未启用 TLS、审计插件、最小权限账户等生产能力。

---

## 11. 对前序阶段的影响

- Phase 1.1–1.4 的数据库连接、迁移、双写、查询与审计逻辑**未修改**。
- 原先手工创建的 `eae-postgres` 容器可由 Compose 统一管理；本次验证已用 Compose 容器替换并保留数据卷。
- README 中“重启清空”的过时描述已修正，避免误导使用者。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**具备进入下一阶段的条件。**

理由：

- PostgreSQL 现在有可复现、可校验、密码强制注入的 Compose 启动方式。
- 全新数据卷上完成 `0001 → 0002 → 0003` 全量迁移。
- 26 条真实 PostgreSQL 集成测试、666 条单元测试、43 条 API/SSE 冒烟全部通过。
- 未改业务代码，默认内存行为不变。

### 12.2 下一阶段建议

1. **Auth / RBAC 基础**：登录、用户/角色/部门、Task/Report/Audit 所有权与部门隔离。
2. **持久化补偿 / 对账**：数据库故障期间的内存记录在恢复后同步。
3. **MinIO**：报告附件对象存储，先在 Compose 中启用并增加后端实现。
4. **CI**：把 Compose 启动、迁移与集成测试接入流水线。
5. **审计归档**：按时间分区、冷热分层与防篡改链。

### 12.3 停止点

按用户指示，本阶段完成后不再等待确认，直接进入下一阶段。
