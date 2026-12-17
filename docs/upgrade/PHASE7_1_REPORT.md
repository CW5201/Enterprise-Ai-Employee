# Phase 7.1 报告：Docker / Docker Compose 一条命令部署

## 1. 阶段目标与范围

Phase 7.1 把「本地能跑」升级为「一条命令部署」：

- 提供可复现的 API 镜像与前端镜像；
- 用一份 `docker/docker-compose.yml` 编排应用真正依赖的服务；
- 容器启动时自动完成 Alembic 迁移与 RBAC / 账号种子；
- 保持应用默认行为不变：**不使用 Docker 时仍是内存后端、auth off**，
  只有 Compose 显式开启 PostgreSQL / MinIO / Trace 持久化。

本阶段不改变任何 API URL、响应结构或 SSE 语义，也不升级无关依赖。

## 2. 交付物

| 文件 | 作用 |
|---|---|
| `docker/Dockerfile.api` | FastAPI + LangGraph 运行镜像（多段参数化，`INSTALL_ML` 可裁剪 torch） |
| `docker/Dockerfile.frontend` | Vue3 构建（Node）→ nginx 静态托管（多阶段） |
| `docker/entrypoint.sh` | 等 PG → `alembic upgrade head` → `src.auth.seed` → 可选 MinIO bucket → exec |
| `docker/nginx.conf` | SPA 静态资源 + `/api`、`/health` 反向代理（SSE 不缓冲） |
| `docker/docker-compose.yml` | 默认 `postgres/minio/api/frontend`，`full` profile 追加 `milvus/neo4j/redis` |
| `docker/.env.docker.example` | 部署模板（两个必填密码、端口、账号、镜像源、构建开关） |
| `.dockerignore` | 排除 `data/postgres` 等大目录、前端 `node_modules/dist`、`.env`、`tests`、`docs` |

## 3. 镜像设计

### 3.1 API 镜像

- 基础镜像参数 `BASE_IMAGE`（默认 `python:3.11-slim`）。
- 先复制 `requirements.txt` 安装依赖，再复制代码，保证依赖层缓存。
- `INSTALL_ML=1`（默认）安装完整 `requirements.txt`（含 sentence-transformers / torch）；
  `INSTALL_ML=0` 仅剔除 `sentence-transformers`，其余依赖不变——代码对 embedding
  是惰性导入，所以 lean 镜像是受支持的离线部署，而不是残缺包。
- 运行用户为非特权 `eae`（uid 10001），并预建 `/app/outputs`、`/app/artifacts`。
- `HEALTHCHECK` 直接请求 `http://127.0.0.1:8000/health`，返回 200 即健康。

### 3.2 前端镜像

- 阶段一使用 Node 构建 `npm ci`（可注入 `NPM_REGISTRY` 镜像源）→ `npm run build`；
- 阶段二使用 nginx 托管 `dist`，并反向代理 `/api`、`/health` 到 `api:8000`。
- 同源部署让 SPA 继续使用相对 URL，EventSource / fetch 流式无需 CORS；
  `proxy_buffering off` + 长超时保证 SSE 逐 token 到达。

### 3.3 镜像体积（本机实测）

| 镜像 | 体积 | 说明 |
|---|---|---|
| `eae-api:local` | **921 MB** | lean（`INSTALL_ML=0`，无 torch） |
| `eae-frontend:local` | **77.1 MB** | nginx + 静态产物 |

完整 ML 镜像未在本机构建（会引入 torch/CUDA 级体积），CI 与本地验证统一使用 lean 镜像。

## 4. 编排设计

默认栈（`docker compose up`）只启动四个服务：

| 服务 | 职责 | 依赖 |
|---|---|---|
| `postgres` | 任务/报告/审计/审批/工作流检查点/Trace/评测持久化 | — |
| `minio` | 报告对象存储（可选，失败时回退 DB 内副本） | — |
| `api` | FastAPI + LangGraph，启动时迁移 + 种子 | postgres、minio（healthy） |
| `frontend` | nginx 托管 SPA + 反代 | api（started） |

`--profile full` 追加真实检索栈：`milvus`、`neo4j`、`redis`。
其中 `redis` 目前**未被应用消费**（工作流/评测仍在进程内），保留给后续 worker 队列，
并放在 `full` profile，避免默认栈出现空闲服务。

关键设计：

- `api` 对 `milvus`/`neo4j` 使用 `depends_on: required: false`，因此默认栈不需要它们；
- `api` 的持久化后端（`TASK_STORE_BACKEND=postgres` 等）只在 Compose 中显式打开；
- `EAE_REGISTRY` 可给第三方镜像加前缀（如 `docker.m.daocloud.io/`），应对 Docker Hub 不可达；
- 所有第三方镜像 tag 显式固定，不使用 `latest`。

## 5. 配置与环境变量

`docker/.env.docker.example` 列出全部可调项：

- 必填密码：`POSTGRES_PASSWORD`、`MINIO_ROOT_PASSWORD`（Compose 用 `:?` 强制，缺失即拒绝启动）；
- 端口：`POSTGRES_HOST_PORT=55432`、`API_HOST_PORT=8000`、`FRONTEND_HOST_PORT=5173` 等；
- 账号：`EAE_AUTH_MODE=off`（默认开放演示）、`EAE_ADMIN_*`；
- 检索：`EAE_RAG_BACKEND=fake`、`LLM_FORCE_OFFLINE=1`；
- 构建：`EAE_REGISTRY`、`EAE_INSTALL_ML=0`、`EAE_PYTHON_IMAGE`、`EAE_NODE_IMAGE`、`EAE_NGINX_IMAGE`、`EAE_NPM_REGISTRY`；
- 可选 profile：`NEO4J_PASSWORD`、`MILVUS_*`、`REDIS_HOST_PORT`。

真实密码不进仓库：`.env` 被 `.gitignore` 忽略，模板中的值是 `CHANGE_ME_*` 占位。

## 6. 持久化与迁移

`docker/entrypoint.sh` 的顺序是幂等且可跳过的：

1. 当 `POSTGRES_ENABLED=true` 时，用 `psycopg` 重试等待 PostgreSQL（默认 60s）；
2. `python -m alembic upgrade head` 应用全部迁移；
3. `python -m src.auth.seed` 创建权限/角色，并按环境变量创建管理员与审批人；
4. 当 `MINIO_ENABLED=true` 时确保报告 bucket 存在（失败只记录日志，不阻断启动）；
5. `exec` 启动 uvicorn。

`SKIP_DB_INIT=1` 可完全跳过 1-4，用于纯内存/调试模式。

## 7. 构建与运行验证

本机实际执行（镜像源被墙，全部走镜像前缀）：

```powershell
docker build --build-arg BASE_IMAGE=docker.m.daocloud.io/library/python:3.11-slim `
  --build-arg INSTALL_ML=0 -f docker/Dockerfile.api -t eae-api:local .

docker build --build-arg NODE_IMAGE=docker.m.daocloud.io/library/node:22-alpine `
  --build-arg NGINX_IMAGE=docker.1ms.run/library/nginx:1.27-alpine `
  --build-arg NPM_REGISTRY=https://registry.npmmirror.com `
  -f docker/Dockerfile.frontend -t eae-frontend:local .
```

Compose 校验：

- base `config` 通过；
- `--profile full config --services` 输出 `redis postgres milvus minio neo4j api frontend`；
- E2E override `config` 通过。

启动验证（缓存层命中时重排/启动 3.9s）：

- `docker compose ... up -d --no-deps --build api frontend` 成功；
- entrypoint 日志显示 11 个迁移依次应用、`auth seed ok`、`approver ok`；
- `/health` 经 nginx 返回 200（`status` 可为 `degraded`：offline LLM / 无 embedding 属预期）；
- 登录、RBAC、工作流列表、审批、报告、注销均在真实容器栈中验证通过。

## 8. 镜像体积与启动耗时

- lean API：921 MB；前端：77.1 MB；
- 首次构建时间取决于依赖下载（本机受镜像源影响），增量重建（代码变更）约数秒；
- 冷启动到 `/health` 200：本轮实测约 40s 内（含迁移 + 种子 + uvicorn），
  `docker inspect` 的 health 从 `starting` 转为 `healthy` 后即可用。

## 9. 网络 / 镜像源限制与绕行

本机**无法直连 Docker Hub**（`dial tcp ...:443` 超时）。可用的绕行：

- Python / Node / Postgres：`docker.m.daocloud.io/library/...`；
- nginx / redis / neo4j / minio（部分）：`docker.1ms.run/...`；
- npm：`https://registry.npmmirror.com`；
- Playwright 浏览器：`PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright`。

Compose 通过 `EAE_REGISTRY` 统一加前缀，模板默认留空（GitHub Actions 直连 Docker Hub 正常）。

**MinIO 镜像在本机所有尝试的镜像源上均拉取失败**（404 / 403 / 429），因此本地全栈验收
使用 `MINIO_ENABLED=false` 的临时 override 完成；报告正文由 PostgreSQL 中保存的副本提供
（`src/api/routes/reports.py` 的 `_markdown` 回退逻辑），功能闭环不受影响。

后续 GitHub Actions 首跑又发现官方 `minio/minio` 的发布标签已从 Docker Hub 移除，
Compose 默认镜像已切换为社区维护的 `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`
（同源 MinIO 服务端，`MINIO_IMAGE` 可覆盖）；本机经镜像源拉取后验证健康端点与
minio 客户端对象读写通过，CI E2E 使用真实服务。

## 10. 已知限制

1. 本机 Docker Hub 不可达，只能使用镜像前缀（MinIO 改由 `pgsty/minio` 镜像源获取并已验证，见 §9）。
2. `redis` 服务已编排但应用尚未消费（工作流/评测仍在进程内）。
3. 默认 `EAE_AUTH_MODE=off` 是为保持旧行为；需要登录时显式切换 `required` 并配置账号。
4. 前端产物单 chunk 约 2.26 MB（gzip 742 KB），Vite 给出 chunk 体积告警；未在本阶段做代码分割。
5. 仅验证 linux/amd64（Docker Desktop WSL2）；未构建多架构镜像。

## 11. 运行方式与验证记录

```bash
# 1. 准备环境文件
cp docker/.env.docker.example .env       # 修改两个 CHANGE_ME 密码

# 2. 一条命令启动
docker compose --env-file .env -f docker/docker-compose.yml up -d --build

# 3. 访问
#    http://localhost:5173          工作台
#    http://localhost:8000/docs     API 文档
#    http://localhost:5173/health   经 nginx 的健康检查
```

验证记录：

| 项 | 结果 |
|---|---|
| base compose config | 通过 |
| `full` profile 服务清单 | 7 个服务 |
| E2E override config | 通过 |
| API 镜像构建（lean） | 成功，921 MB |
| 前端镜像构建 | 成功，77.1 MB |
| entrypoint 迁移 + 种子 | 11 个迁移 + admin + approver |
| `/health`（经 nginx） | 200 |
| 登录 / RBAC / 审批 / 报告 / 注销 | 通过 |

## 12. 结论与交付清单

Phase 7.1 完成：

- [x] API / 前端 Dockerfile；
- [x] Compose 编排（默认 4 服务 + `full` profile）；
- [x] 启动自动迁移与种子；
- [x] 部署环境模板与 `.dockerignore`；
- [x] 真实构建、真实启动、真实接口验证。

遗留到后续阶段：CI 固化（7.2）、浏览器验收（7.3）、文档总报告（7.4）。
