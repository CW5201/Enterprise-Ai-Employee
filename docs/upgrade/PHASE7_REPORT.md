# Phase 7 总报告：从「本地可跑」到「一条命令部署 + CI + 浏览器验收」

## 1. 执行摘要

Phase 7 把前六个阶段的能力收拢成可交付形态：

- **一条命令部署**：`docker compose up -d --build` 启动 FastAPI + Vue3 + PostgreSQL
  （可选 MinIO / Milvus / Neo4j / Redis），启动即迁移与建账号；
- **CI 门禁**：ruff + 1167 条单元测试 + 87 条真实 PostgreSQL 集成 + `alembic check`
  + 前端类型/单测/构建 + 镜像构建与 `/health` 冒烟；
  GitHub Actions 真实 runner 上 `ci` 四 job 与 `e2e` 均已通过；
- **浏览器验收**：Playwright 在真实 Docker 栈上走完「登录 → 任务 → 审批 → 恢复 →
  Trace → 报告」七步，**1 passed**（本地 10.6s，GitHub Actions 10s）；
- **文档交付**：README、ARCHITECTURE、四份分阶段报告与本总报告。

更重要的是，端到端验收抓到了单元测试覆盖不到的三个真实缺陷，并已修复（见 §6）。

## 2. 交付矩阵

| 子阶段 | 交付 | 状态 | 证据 |
|---|---|---|---|
| 7.1 Docker / Compose | API/前端镜像、entrypoint、编排、环境模板 | ✅ | 镜像 921 MB / 77.1 MB；12 个服务配置可解析；全栈启动 healthy |
| 7.2 CI | `ci.yml` 四 job | ✅ | GitHub Actions run `50060253828` 四 job 全绿；干净 checkout 单测 1159 passed / 1 skipped |
| 7.3A 后端认证 | `/api/auth/status`、双账号种子 | ✅ | 44 条认证单测；登录/RBAC 冒烟通过 |
| 7.3B 前端登录 | token / 守卫 / 401 / SSE / 下载 | ✅ | 65 条前端测试、type-check、build 通过 |
| 7.3C E2E | Playwright 七步 + E2E 编排 + 夹具 | ✅ | GitHub Actions run `50060253769`：栈启动 healthy，**1 passed (10s)** |
| 7.4 文档 | README / ARCHITECTURE / 5 份报告 | ✅ | 本目录 |

## 3. 关键设计决策

1. **默认行为不变**：不启动 Docker 时仍是内存后端、`EAE_AUTH_MODE=off`；
   Compose 显式选择 PostgreSQL / MinIO / Trace。容器不是新的业务分支。
2. **认证状态显式化**：新增 `/api/auth/status`，SPA 不再靠散落的 401 猜测模式；
   `authenticated = Boolean(user)`，token 失效不会被误判为已登录。
3. **401 解耦**：`api/*` 通过回调注册 401 处理，不反向依赖 router/pinia，避免循环引用。
4. **SSE / 下载必须带 token**：`EventSource` 与 `<a href>` 无法加头，
   因此改用 `fetch` 流与 `fetch + blob`。
5. **四眼 + 部门隔离共存**：审批人进入与管理員相同的 `default` 部门，
   隔离规则不放松，只是两个演示身份属于同一部门。
6. **统一 PII 策略**：审批载荷、报告、Trace、日志共用 `src/core/pii_redaction`，
   凭据 `***`、邮箱 `[EMAIL_REDACTED]`，在写入时生效。
7. **质量门禁分层**：`ruff check` 阻断；`ruff format` / `mypy` advisory，
   把历史债如实记录而不是伪装通过。

## 4. 验证证据（本轮实测）

| 项 | 结果 |
|---|---|
| `ruff check src tests alembic scripts` | All checks passed |
| `pytest tests/unit -q` | **1167 passed** |
| 9 个真实 PostgreSQL 集成文件 | **87 passed**（约 56s） |
| `python -m alembic check` | No new upgrade operations detected |
| `npm run test`（Vue3） | **12 文件 / 65 测试通过** |
| `npm run type-check` | 通过 |
| `npm run build` | 通过（19.34s，单 chunk 2.26 MB） |
| API 镜像（lean） | 构建成功，921 MB |
| 前端镜像 | 构建成功，77.1 MB |
| Compose 全栈 | 迁移 11 个版本 + admin + approver，`/health` 200 |
| API 冒烟 | 双账号登录、RBAC、工作流、审批、报告、注销全部通过 |
| Playwright 七步 | **1 passed，10.6s**（本地）；GitHub Actions 10s |
| 干净 checkout（无 `wwi.duckdb`）Linux 容器单测 | **1159 passed, 1 skipped** |
| GitHub Actions `ci`（run `50060253828`） | **success**：python / postgres / frontend / docker 四 job |
| GitHub Actions `e2e`（run `50060253769`） | **success**：构建启动 90s、健康等待 6s、Playwright 10s |

## 5. 存储迁移矩阵

| 能力 | 本地默认 | Compose 部署 |
|---|---|---|
| 任务历史 | 内存 | PostgreSQL |
| 报告正文 | 内存 | PostgreSQL（+ 可选 MinIO 对象） |
| 工具审计 | 内存 | PostgreSQL |
| 审批队列 | 内存 | PostgreSQL |
| 工作流运行 | 内存 | PostgreSQL |
| 工作流检查点 | 内存 | PostgreSQL |
| Trace | 关闭 | PostgreSQL |
| 评测运行 | 内存 | PostgreSQL |
| 认证 | off | off / required（+ PostgreSQL） |
| 检索 | 真实 Milvus | fake（默认）/ `--profile full` 真实栈 |

## 6. 缺陷修复记录（E2E 发现）

| # | 现象 | 根因 | 修复 |
|---|---|---|---|
| 1 | 流式任务点「查看 Trace」无反应 | 前端未把 `completed` 事件的 `request_id` 写入结果 | `TasksView.vue` 写入 `request_id` |
| 2 | 审批人看不到管理员的审批 | 审批人种子无部门，被部门隔离过滤 | `seed.py` 让审批人进 `default` 部门 |
| 3 | 审批载荷出现原始邮箱 | 只按敏感键名掩码，未做 PII 文本脱敏 | 改用统一 `redact_value`，邮箱 → `[EMAIL_REDACTED]` |

另外修正了 Playwright 定位方式：Element Plus 把 `data-testid` 透传到内部
`<input>/<textarea>`，spec 直接 `fill` 该元素。

### 6.1 GitHub Actions 首跑与修复记录

本地验证通过后推送 `09a6018`，真实 runner 首跑暴露了本地环境掩盖的问题，逐一修复：

| # | 现象 | 根因 | 修复 |
|---|---|---|---|
| 1 | `ci` 的 Unit tests 4 秒失败 exit 2 | 干净 checkout 没有 gitignore 的 `data/runtime/wwi.duckdb`；`test_enterprise_benchmark.py` 导入 `scripts/build_enterprise_tasks.py` 时模块级只读打开该库，pytest 采集期崩溃 | 缺失运行时库时模块级 `pytest.skip`，与既有集成测试策略一致 |
| 2 | 同因再暴露 4 条单测失败（`test_sql_executor_security.py` 3 条、`test_phase6_stream_evidence.py` 1 条） | 测试默认连接本机 WWI 库；干净 checkout 下 `SQLExecutor` 拒绝打开不存在的库 | 3 条执行器测试改用 `tmp_path` 自建小型 DuckDB（4000 行销售表支撑真实 2s 超时测试）；stream evidence 用例构造临时库并 monkeypatch `sql_executor._PROJECT_ROOT` |
| 3 | 失败日志匿名不可读，无法定位 | GitHub 匿名 API 不返回 job logs | 新增 `.github/scripts/annotate.py`，pytest / compose up / health / playwright 失败时把日志尾部输出为 `::error::` annotation |
| 4 | `e2e` 的 compose 步骤即时失败 | Docker Hub 已移除 `minio/minio:RELEASE.2025-04-22T22-12-26Z`（pull access denied） | 默认镜像切换为社区维护的 `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`（同一 MinIO 服务与入口/环境变量/健康端点），模板支持 `MINIO_IMAGE` 覆盖；本地实测 `/minio/health/live` 200、console 9001、minio Python 客户端建桶/上传/读取/删除全通过 |
| 5 | CI lean 安装仍拉回 `sentence-transformers`（torch） | `requirements-dev.txt` 的 `-r requirements.txt` 把过滤后的运行时依赖重新引入 | 过滤掉该行后单独安装 lean runtime + dev 依赖 |

修复提交：`cd03b7f`（单测自洽 + annotation + lean 安装）、`247cd53`（MinIO 镜像）。
最终 `ci` 与 `e2e` 在真实 runner 上均通过：`ci` run `50060253828`（4/4 job success），
`e2e` run `50060253769`（stack healthy，Playwright 七步 1 passed 10s）。干净 checkout 的
Linux 容器单测 1159 passed / 1 skipped，本机全量 1167 passed。

## 7. 新增文件（按类别）

- **部署**：`.dockerignore`、`docker/Dockerfile.api`、`docker/Dockerfile.frontend`、
  `docker/entrypoint.sh`、`docker/nginx.conf`、`docker/docker-compose.e2e.yml`、
  `docker/.env.docker.example`、`docker/.env.e2e.example`；
- **CI / E2E**：`.github/workflows/e2e.yml`、`e2e/package.json`、
  `e2e/package-lock.json`、`e2e/playwright.config.ts`、
  `e2e/tests/demo-chain.spec.ts`、`scripts/make_e2e_duckdb.py`；
- **前端**：`src/api/session.ts`、`src/api/auth.ts`、`src/stores/auth.ts`、
  `src/views/auth/LoginView.vue`、`src/api/session.test.ts`、`src/stores/auth.test.ts`；
- **文档**：`docs/upgrade/PHASE7_{1,2,3,4}_REPORT.md`、本报告。

## 8. 修改文件（按类别）

- **后端**：`src/api/routes/auth.py`、`src/auth/seed.py`、`src/skills/approval_queue.py`；
- **前端**：`api/client.ts`、`api/reports.ts`、`api/stream.ts`、`api/workflows.ts`、
  `components/Header.vue`、`main.ts`、`router/index.ts`、五个视图；
- **CI / 编排**：`.github/workflows/ci.yml`、`docker/docker-compose.yml`、`.gitignore`；
- **测试**：`tests/unit/test_auth_security.py`。

## 9. 环境限制（如实记录）

1. 本机 **Docker Hub 不可达**，全程使用镜像前缀（daocloud / 1ms）；
2. **官方 MinIO 镜像已从 Docker Hub 移除**；改用社区维护的
   `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`（同源 MinIO 服务端，本机经镜像源拉取
   并实测健康检查与对象读写通过；CI 上由 compose 正常拉取并 healthy）。本机早期
   本地 E2E 仍以 `MINIO_ENABLED=false` 运行，CI E2E 使用真实 MinIO 服务；
3. **GitHub Actions 首跑已完成**：`ci` 与 `e2e` 均通过（见 §6.1）；
4. `mypy` / `ruff format` 为 advisory（220 文件 / 252 错误的历史债）；
5. `redis` 已编排未被消费；
6. E2E 使用固定演示数据与 Chromium 单浏览器；
7. 前端单 chunk 偏大，未做代码分割。

## 10. 使用方式

```bash
# 演示（auth off）
cp docker/.env.docker.example .env
docker compose --env-file .env -f docker/docker-compose.yml up -d --build
# http://localhost:5173

# 验收（auth required + 四眼）
cp docker/.env.e2e.example .env.e2e
python scripts/make_e2e_duckdb.py
docker compose --env-file .env.e2e \
  -f docker/docker-compose.yml -f docker/docker-compose.e2e.yml up -d --build
cd e2e && npm ci && npx playwright install chromium && npx playwright test
```

## 11. 风险与回滚

- **风险**：第三方镜像源或 MinIO 镜像标签再次变动（可用 `MINIO_IMAGE` / `EAE_REGISTRY`
  覆盖）；E2E 依赖固定演示数据；MinIO 本地不可用时只影响对象存储，不影响报告下载。
- **回滚**：`git revert`；`docker compose down`；Alembic `downgrade`（先备份）；
  `pii_redaction.enabled=false` 可回退脱敏行为（不推荐）。

## 12. 结论

Phase 7 完成「可部署、可守护、可验收、可交付」四件事，且过程中没有改变旧的
API 契约与默认行为。三个由端到端验收暴露的缺陷均已修复并有回归覆盖；
GitHub Actions 首跑暴露的干净 checkout 依赖、MinIO 镜像下线与诊断盲区也已修复，
`ci` 与 `e2e` 在真实 runner 上全绿。

Phase 7 的边界到此为止；Phase 8 转入论文与答辩，不再扩张技术栈。
