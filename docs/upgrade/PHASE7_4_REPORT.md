# Phase 7.4 报告：文档交付与总体验收

## 1. 阶段目标与范围

Phase 7.4 是 Phase 7 的收尾：把 7.1–7.3 的实现与验证结果固化到文档，
并给出一次完整的「一条命令部署 + 全量验证」证据链。

本阶段不新增业务能力，只做：

- README 的部署入口与 Roadmap 状态；
- ARCHITECTURE 的部署拓扑与存储迁移矩阵；
- Phase 7 四份分阶段报告 + 一份总报告；
- 全量回归与工作区清理。

## 2. 文档交付清单

| 文档 | 内容 |
|---|---|
| `docs/upgrade/PHASE7_1_REPORT.md` | Docker / Compose 部署 |
| `docs/upgrade/PHASE7_2_REPORT.md` | CI 四个 job 与质量门禁取舍 |
| `docs/upgrade/PHASE7_3_REPORT.md` | 登录链路、四眼审批、Playwright 七步验收 |
| `docs/upgrade/PHASE7_4_REPORT.md` | 本文档：文档交付与总体验收 |
| `docs/upgrade/PHASE7_REPORT.md` | Phase 7 总报告（执行摘要 + 交付矩阵 + 证据） |
| `README.md` | 新增「一条命令部署」小节；Roadmap 的 Phase 7 更新为已完成 |
| `docs/ARCHITECTURE.md` | 新增部署架构与存储迁移矩阵 |

## 3. README 更新

- 在技术栈与项目结构之间新增 `## 14.5 一条命令部署（Docker Compose，Phase 7）`：
  - 三步：复制环境模板 → 修改两个必填密码 → `docker compose up -d --build`；
  - 端口：`5173` 工作台、`8000` API 文档、`/health` 经 nginx；
  - 说明 `full` profile 与 `EAE_REGISTRY` 镜像前缀；
  - 指向四份 Phase 7 报告。
- Roadmap 表把 `Phase 7 | Docker + CI | ⬜ 未开始` 更新为
  `✅ 已完成（7.1 部署 / 7.2 CI / 7.3 登录与 E2E / 7.4 文档）`。

## 4. ARCHITECTURE 更新

新增 `## 22. 部署架构（Phase 7）`：

- Compose 拓扑：`frontend(nginx) → api(FastAPI) → postgres / minio`，
  可选 `milvus / neo4j / redis`；
- 容器职责与健康检查；
- **存储迁移矩阵**：同一种能力在「本地默认」与「Compose 部署」下的后端切换：

| 能力 | 本地默认 | Compose 部署 |
|---|---|---|
| 任务历史 | 内存 | PostgreSQL |
| 报告正文 | 内存 | PostgreSQL（+ MinIO 对象，可选） |
| 工具审计 | 内存 | PostgreSQL |
| 审批队列 | 内存 | PostgreSQL |
| 工作流运行 / 检查点 | 内存 / 内存 | PostgreSQL / PostgreSQL |
| Trace | 关闭 | PostgreSQL |
| 评测运行 | 内存 | PostgreSQL |
| 认证 | off | off 或 required（+ PostgreSQL） |
| 检索 | 真实 Milvus | fake（默认）或 `--profile full` 真实栈 |

原则：**默认行为不变，部署显式选择持久化**；容器只是把已有后端接上，不引入新的业务分支。

## 5. 总体验证矩阵

| 验证项 | 命令 | 结果 |
|---|---|---|
| 后端 lint | `ruff check src tests alembic scripts` | 通过 |
| 后端单元 | `pytest tests/unit -q` | 1167 passed |
| 真实 PG 集成 | 9 个文件 + `alembic check` | 87 passed，无漂移 |
| 前端类型 | `npm run type-check` | 通过 |
| 前端单测 | `npm run test` | 12 文件 / 65 通过 |
| 前端构建 | `npm run build` | 通过 |
| 镜像构建 | API（lean）+ 前端 | 921 MB / 77.1 MB |
| 全栈启动 | compose（真实 PG + nginx） | 迁移 + 种子 + healthy |
| API 冒烟 | 登录 / RBAC / 工作流 / 报告 / 注销 | 通过 |
| 浏览器验收 | `npx playwright test` | **1 passed（10.6s）** |

## 6. 一条命令部署复现

```bash
# 普通演示（auth off）
cp docker/.env.docker.example .env
# 修改 POSTGRES_PASSWORD / MINIO_ROOT_PASSWORD
docker compose --env-file .env -f docker/docker-compose.yml up -d --build
# http://localhost:5173

# 需要登录 + 四眼审批（E2E 验收栈）
cp docker/.env.e2e.example .env.e2e
python scripts/make_e2e_duckdb.py
docker compose --env-file .env.e2e \
  -f docker/docker-compose.yml -f docker/docker-compose.e2e.yml up -d --build
cd e2e && npm ci && npx playwright install chromium && npx playwright test
```

## 7. 安全与隐私

- 真实密码只从环境变量读取，仓库只保留 `CHANGE_ME_*` 模板；
- `.env` / `.env.e2e` 被 `.gitignore` 忽略；
- 审批载荷、报告正文、Trace、日志统一走 `src/core/pii_redaction`：
  - 凭据键 → `***`；
  - 邮箱 → `[EMAIL_REDACTED]`，手机号 / 身份证 / 银行卡 / IP 同理；
- 报告下载走鉴权后的 blob，不会因为直链而绕过 401；
- 四眼原则在服务端强制，前端只是呈现。

## 8. 变更文件清单

### 新增

- 部署：`.dockerignore`、`docker/Dockerfile.api`、`docker/Dockerfile.frontend`、
  `docker/entrypoint.sh`、`docker/nginx.conf`、`docker/docker-compose.e2e.yml`、
  `docker/.env.docker.example`、`docker/.env.e2e.example`；
- CI / E2E：`.github/workflows/e2e.yml`、`e2e/package.json`、`e2e/package-lock.json`、
  `e2e/playwright.config.ts`、`e2e/tests/demo-chain.spec.ts`、`scripts/make_e2e_duckdb.py`；
- 前端：`src/api/session.ts`、`src/api/auth.ts`、`src/stores/auth.ts`、
  `src/views/auth/LoginView.vue`、`src/api/session.test.ts`、`src/stores/auth.test.ts`；
- 文档：本目录四份 Phase 7 报告 + 总报告。

### 修改

- 后端：`src/api/routes/auth.py`、`src/auth/seed.py`、`src/skills/approval_queue.py`；
- 前端：`api/client.ts`、`api/reports.ts`、`api/stream.ts`、`api/workflows.ts`、
  `components/Header.vue`、`main.ts`、`router/index.ts`、
  `views/{approvals,reports,tasks,trace,workflows}/*`；
- CI / 编排：`.github/workflows/ci.yml`、`docker/docker-compose.yml`、`.gitignore`；
- 测试：`tests/unit/test_auth_security.py`（审批人部门断言）。

## 9. 已知限制汇总

1. 本机 Docker Hub 不可达，使用镜像前缀；早期本地 E2E 以 `MINIO_ENABLED=false` 运行
   （报告回退 DB 副本）。官方 `minio/minio` 镜像已从 Docker Hub 移除，现默认
   `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`（可用 `MINIO_IMAGE` 覆盖），CI E2E 使用真实服务。
2. GitHub Actions 首跑已完成并修复暴露的问题（`cd03b7f`、`247cd53`）：
   `ci` run `50060253828` 与 `e2e` run `50060253769` 均 success，记录见总报告 §6.1。
3. `mypy` 与 `ruff format --check` 为 advisory（历史技术债，见 7.2 §9）。
4. `redis` 已编排但未被消费。
5. E2E 固定演示数据与 Chromium 单浏览器。
6. 前端单 chunk 约 2.26 MB，未做代码分割。

## 10. 回滚方式

- 应用代码回滚：`git revert` 对应提交；
- 部署回滚：停止 Compose 栈即可，业务默认后端仍是内存，不依赖容器；
- 数据回滚：Alembic 支持 `downgrade`，但生产数据应先用备份；
- 前端回滚：重新构建上一个 tag 的镜像；
- 隐私策略回滚：`pii_redaction.enabled=false` 可恢复 Phase 6.3 之前的输出（不推荐）。

## 11. 结论

Phase 7 的四项子目标全部落地并可复现：

- **部署**：一条命令起全栈，启动即迁移与种子；
- **CI**：lint、单测、真实 PG、前端、镜像五道门禁；
- **验收**：真实浏览器走完七步业务链，并修掉三个真实缺陷；
- **文档**：README / ARCHITECTURE / 分阶段报告 / 总报告齐全。

## 12. 后续（Phase 8）

Phase 8 聚焦论文与答辩，不在本阶段扩张技术栈。后续工程收尾（非 Phase 7 范围）：

- 单独安排一次「格式化 + mypy 收敛」；
- 如需水平扩展，再引入 `redis` 作为 worker 队列并拆分工作流执行。

GitHub Actions 首跑与修复已在 Phase 7 内完成（见 §9、总报告 §6.1）。
