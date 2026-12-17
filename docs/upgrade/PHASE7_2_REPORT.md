# Phase 7.2 报告：持续集成（GitHub Actions）

## 1. 阶段目标与范围

Phase 7.2 把本地验证固化成 CI 门禁，保证：

- 后端 lint 与单元测试（无数据库、无网络、fake RAG）；
- 真实 PostgreSQL 集成测试 + `alembic check` 无漂移；
- 前端类型检查、单元测试、生产构建；
- Docker Compose 配置有效、镜像可构建、`/health` 可响应。

`e2e.yml` 单独承载 Playwright 验收（Phase 7.3C），避免把慢速 Docker 验收塞进主 CI。

## 2. 四个 job 设计

| job | 内容 | 是否需要外部服务 |
|---|---|---|
| `python` | `ruff check` + `pytest tests/unit` | 否（内存 + fake RAG） |
| `postgres` | 9 个集成文件 + `alembic check` | GitHub 托管 PostgreSQL 16 |
| `frontend` | `vue-tsc` + `vitest` + `vite build` | 否 |
| `docker` | compose config + API/前端镜像构建 + `/health` 冒烟 | Docker（runner 自带） |

## 3. `python` job

- Python 3.11 + pip 缓存（`requirements.txt` / `requirements-dev.txt`）；
- 安装依赖时剔除 `sentence-transformers`：没有测试需要 torch，安装它会让每次运行多出数 GB；
- `ruff check src tests alembic scripts` **阻断**；
- `ruff format --check .` 与 `mypy` 为 **advisory**（`|| true`），原因见 §9；
- `pytest tests/unit -q`。

本地对应命令：

```powershell
python -m ruff check src tests alembic scripts
python -m pytest tests/unit -q
```

## 4. `postgres` job

- `services.postgres` 使用 `postgres:16-alpine`，库名 `eae_test`，healthcheck 就绪后开始；
- 环境变量固定为 `POSTGRES_INTEGRATION=1`、`EAE_RAG_BACKEND=fake`、`EAE_AUTH_MODE=off`；
- 跑 9 个真实持久化文件：

```
test_postgres_infra.py
test_task_report_persistence.py
test_auth_rbac.py
test_department_isolation.py
test_approval_persistence.py
test_workflow_persistence.py
test_trace_persistence.py
test_evaluation_runs.py
test_security_matrix.py
```

- 最后 `python -m alembic check`，确保模型与迁移零漂移。

本地等价命令（端口可不同）：

```powershell
$env:POSTGRES_INTEGRATION='1'
$env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'
$env:POSTGRES_USER='eae'
$env:POSTGRES_PASSWORD='CHANGE_ME_postgres'
python -m pytest tests/integration/test_postgres_infra.py tests/integration/test_task_report_persistence.py tests/integration/test_auth_rbac.py tests/integration/test_department_isolation.py tests/integration/test_approval_persistence.py tests/integration/test_workflow_persistence.py tests/integration/test_trace_persistence.py tests/integration/test_evaluation_runs.py tests/integration/test_security_matrix.py -q
python -m alembic check
```

## 5. `frontend` job

- Node 22 + npm 缓存（`src/frontend/Vue3/package-lock.json`）；
- `npm ci` → `npm run type-check` → `npm run test` → `npm run build`，全部阻断。

## 6. `docker` job

1. `docker compose --env-file docker/.env.docker.example -f docker/docker-compose.yml config --quiet`
   验证编排与环境模板自洽（含 `:?` 必填密码）；
2. `docker build --build-arg INSTALL_ML=0 -f docker/Dockerfile.api -t eae-api:ci .`；
3. `docker build -f docker/Dockerfile.frontend -t eae-frontend:ci .`；
4. `docker run -d ... eae-api:ci`，循环请求 `http://127.0.0.1:18000/health` 直到 200，
   失败时打印容器日志并退出 1；
5. `if: always()` 清理容器。

该 job 不依赖 PostgreSQL/MinIO：镜像默认内存后端、auth off，只证明「镜像能启动并服务」。

## 7. 触发、并发与权限

```yaml
on:
  push: { branches: [main] }
  pull_request: { branches: [main] }
  workflow_dispatch:

concurrency:
  group: ci-${{ github.ref }}
  cancel-in-progress: true

permissions:
  contents: read
```

E2E 工作流使用独立并发组 `e2e-${{ github.ref }}`，互不取消。

## 8. 可本地复现

CI 的每一步都能在笔记本上原样执行（见 §3-§6）。`docker` job 的冒烟命令：

```bash
docker build --build-arg INSTALL_ML=0 -f docker/Dockerfile.api -t eae-api:ci .
docker run -d --name eae-api-ci -p 18000:8000 \
  -e EAE_RAG_BACKEND=fake -e LLM_FORCE_OFFLINE=1 eae-api:ci
curl -fsS http://127.0.0.1:18000/health
```

本机已用等价命令验证镜像构建与 `/health`（见 Phase 7.1 报告）。

## 9. 质量门禁的取舍

仓库历史上从未统一格式化，`mypy` 也存在存量错误（Phase 7.1 记录为 220 文件 / 252 错误）。
若把 `ruff format --check` 与 `mypy` 设为阻断：

- 每个 PR 都会因为与改动无关的历史问题变红；
- 真正的回归信号被噪声淹没。

因此本阶段把它们设为 **advisory**：输出保留在日志中，但不阻断合并。
这是明确记录的技术债，而不是「已通过」的伪装。后续若要做，应单独一个「格式化 + 类型收敛」阶段，
而不是混在部署阶段里。

`ruff check`（lint）是阻断的，因为它能抓真实缺陷且存量干净。

## 10. 已知限制

1. **首跑已在 GitHub 真实 runner 完成并修复**（提交 `cd03b7f`、`247cd53`）：
   干净 checkout 缺 `data/runtime/wwi.duckdb` 导致采集期 / 执行器 / stream evidence
   相关单测失败，已改为缺失即 skip 或用 `tmp_path` 自建 DuckDB；失败时通过
   `::error::` annotation 输出日志尾部；lean 安装过滤了 `requirements-dev.txt` 的
   `-r requirements.txt`。首跑暴露的 E2E MinIO 镜像下线问题见 Phase 7.3 §11。
   最终 `ci` run `50060253828` 四 job 全绿。
2. `mypy` 与 `ruff format` 非阻断（技术债，见 §9）。
3. `postgres` job 依赖 GitHub 托管服务的端口 5432；本地用 55432 端口映射，命令一致但端口不同。
4. `docker` job 的 `/health` 只验证进程可服务；`status=degraded`（offline LLM / 无 embedding）是预期值。

## 11. 验证记录

| 项 | 本地结果 / GitHub Actions |
|---|---|
| `ruff check src tests alembic scripts` | All checks passed |
| `pytest tests/unit -q` | 本地 1167 passed；干净 checkout Linux 容器 1159 passed / 1 skipped |
| GitHub Actions `ci`（run `50060253828`） | **success**：python / postgres / frontend / docker |
| 9 个真实 PG 集成文件 | 87 passed（约 56s） |
| `alembic check` | No new upgrade operations detected |
| `npm run type-check` | 通过 |
| `npm run test` | 12 文件 / 65 测试通过 |
| `npm run build` | 通过（19.34s） |
| compose config | 通过 |
| API/前端镜像构建 | 成功 |
| `/health` 冒烟 | 200 |

## 12. 结论与交付清单

- [x] `ci.yml`：python / postgres / frontend / docker 四个 job；
- [x] 真实 PostgreSQL 集成 + `alembic check`；
- [x] 镜像构建与健康冒烟；
- [x] 触发、并发、最小权限；
- [x] 质量门禁取舍有书面理由；
- [x] GitHub Actions 首跑（run `50060253828`）四 job 全绿；首跑修复已记录在 §10。
