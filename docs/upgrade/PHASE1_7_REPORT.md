# Phase 1.7 报告对象存储（MinIO）交付报告

- 交付日期：2026-12-08
- 交付范围：MinIO / S3 兼容报告对象存储、`reports.object_key` 迁移、上传与下载回退、Compose MinIO 服务
- 明确不包含：Redis、API / 前端镜像、对象生命周期策略、多租户 bucket、病毒扫描
- 基线提交：`a30103a`（`feat: Phase 1.6 auth and RBAC foundation`）
- 工作分支：`main`
- 结论先行：**报告 Markdown 现在可选上传到 MinIO，`GET /api/reports/{id}` 与下载接口优先读取对象、失败自动回退 PostgreSQL / 内存正文。默认关闭，旧行为不变。真实 PostgreSQL 已验证 `object_key` 迁移与重启式读取；受本机网络限制无法拉取 MinIO 镜像，真实 MinIO 服务未启动（已如实记录，未用假服务冒充真实验收）。**

---

## 1. 阶段目标与范围

### 1.1 来源

审计方案 Phase 1 交付项：

> Task/Report/Audit 持久化；MinIO 报告对象；重启恢复测试。
> Docker Compose 增加 postgres/redis/minio。

Phase 1.2–1.4 已完成 Task / Report / Audit 的 PostgreSQL 持久化；1.5 完成 Compose PostgreSQL；1.6 完成 Auth / RBAC。Phase 1.7 补齐 **报告对象存储**。

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| Compose | 启用 `minio` 服务（9000 / 9001，持久化卷，健康检查） |
| 配置 | `object_storage`（enabled / endpoint / access_key / secret_key / bucket / secure） |
| 存储层 | `MinioReportObjectStore`，上传 / 读取 / 删除 / 健康检查 |
| 数据库 | `reports.object_key`（Alembic `0005_report_object_storage`） |
| 写入 | 报告生成后尽力上传，成功记录 object key |
| 读取 | 详情 / 下载优先 MinIO，失败回退 Markdown 副本 |
| 种子 | `python -m src.storage.seed` 幂等创建 bucket |
| 默认 | `MINIO_ENABLED=false`，不依赖 MinIO |

### 1.3 本阶段明确不做

- 不引入 Redis，不容器化 API / 前端。
- 不做对象加密、版本控制、生命周期 / 归档策略。
- 不改变报告 API 的 URL、字段与下载语义。
- 不把 Markdown 正文从 PostgreSQL 中移除；保留为回退副本。

---

## 2. 设计选择

### 2.1 为什么保留 PostgreSQL 正文

对象存储是可选增强，不是新的单点依赖。如果只把正文放 MinIO：

- MinIO 短暂不可用会让历史报告详情 / 下载直接失败；
- 未启用 MinIO 的部署需要另一条代码路径；
- 旧报告（Phase 1.2 写入）没有对象，必须兼容。

因此本阶段采用**双写**：

1. `reports.markdown` 继续保存正文（旧行为、回退）；
2. 启用 MinIO 时额外上传 `reports/{id}.md`，并把 key 写入 `reports.object_key`；
3. 读取时优先对象，失败或对象不存在时使用数据库正文。

### 2.2 为什么用 `object_key` 列而不是独立 `report_objects` 表

审计方案的示意 schema 提到 `report_objects`。本阶段选择在 `reports` 上增加一个可空 `object_key`：

- 一个报告只有一个当前对象，1:1 关系不需要额外表；
- 迁移更小，`alembic check` 更容易保持一致；
- 仍满足“重启后能定位对象”的核心需求。

若后续需要多版本对象、对象级元数据或独立保留策略，再拆出 `report_objects` 表即可。

---

## 3. 数据模型与迁移

### 3.1 `reports.object_key`

| 列 | 类型 | 可空 | 说明 |
| --- | --- | --- | --- |
| `object_key` | `VARCHAR(512)` | 是 | MinIO 对象 key；未上传或上传失败时为 `NULL` |

对象 key 规则：

```text
reports/{report_id}.md
```

确定性 key 让“数据库有报告但 `object_key` 为空”的旧数据也能在启用 MinIO 后尝试读取。

### 3.2 Alembic

`alembic/versions/0005_report_object_storage.py`

- `down_revision = "0004_auth_rbac_foundation"`
- `upgrade()` 增加 `object_key`
- `downgrade()` 删除该列
- 真实 PostgreSQL 上已验证降级到 `0004` 再升级到 head

---

## 4. 对象存储实现

### 4.1 配置

```yaml
object_storage:
  enabled: ${MINIO_ENABLED:-false}
  endpoint: ${MINIO_ENDPOINT:-127.0.0.1:9000}
  access_key: ${MINIO_ACCESS_KEY:-}
  secret_key: ${MINIO_SECRET_KEY:-}
  bucket: ${MINIO_BUCKET:-eae-reports}
  secure: ${MINIO_SECURE:-false}
```

`ObjectStorageSettings.configured` 要求 `enabled` 且有 endpoint / access key / secret key / bucket。凭据只从环境变量读取，不写入 YAML 或日志。

### 4.2 `MinioReportObjectStore`

`src/storage/object_store.py`

| 方法 | 行为 |
| --- | --- |
| `ensure_bucket()` | bucket 不存在时创建；幂等 |
| `put_report(report_id, markdown)` | 上传 `text/markdown`，返回确定性 key |
| `get_report(object_key)` | 读取并解码；对象不存在返回 `None` |
| `remove_report(object_key)` | 删除对象（测试 / 未来保留策略） |
| `health()` | 返回可达性、bucket、是否存在；不抛异常 |

实现使用 `minio==7.2.20`（S3 兼容客户端）。客户端在对象存储真正启用时才构造；默认关闭时不会建立连接。

### 4.3 工厂

`get_report_object_store()`：

- `MINIO_ENABLED=false` → `None`；
- 启用但 endpoint / 凭据不完整 → 一次性 warning 后 `None`；
- 初始化失败 → warning 后 `None`；
- 启用且完整 → `MinioReportObjectStore`。

任何失败都不会让应用启动失败或让报告接口 500。

---

## 5. 写入与读取路径

### 5.1 写入

`record_run_report()` 的顺序调整为：

1. 组装 Markdown；
2. 写入进程内 `_reports`；
3. `_upload_report_object()`：尽力上传，成功写入 `object_key`；
4. `_mirror_report()`：写入 PostgreSQL（包含 `object_key`）。

上传失败只记录 warning，报告仍保存在内存 / PostgreSQL。

### 5.2 读取

`_markdown(record)`：

1. 取出数据库 / 内存中的 `markdown` 作为 fallback；
2. 对象存储未启用 → 直接返回 fallback；
3. key 优先使用 `record["object_key"]`，缺失时使用确定性 key；
4. `get_report(key)` 成功 → 返回对象正文；
5. 对象不存在或读取异常 → 返回 fallback。

`GET /api/reports/{id}` 与 `GET /api/reports/{id}/download` 都走该函数，因此 URL、响应模型与下载文件名不变。

### 5.3 列表

`GET /api/reports` 不读取对象正文；`object_key` 被 `_summary()` 排除，响应字段与旧版一致。

---

## 6. Compose MinIO

`docker/docker-compose.yml` 新增：

```yaml
minio:
  image: ${MINIO_IMAGE:-minio/minio:RELEASE.2025-04-22T22-12-26Z}
  container_name: eae-minio
  restart: unless-stopped
  command: ["server", "/data", "--console-address", ":9001"]
  environment:
    MINIO_ROOT_USER: ${MINIO_ROOT_USER:-eae}
    MINIO_ROOT_PASSWORD: ${MINIO_ROOT_PASSWORD:?set MINIO_ROOT_PASSWORD in .env}
  ports:
    - "${MINIO_API_PORT:-9000}:9000"
    - "${MINIO_CONSOLE_PORT:-9001}:9001"
  volumes:
    - ../data/minio:/data
  healthcheck:
    test: ["CMD-SHELL", "curl -f http://localhost:9000/minio/health/live || exit 1"]
```

设计要点：

- 端口与 PostgreSQL 一样可通过环境变量覆盖，默认 9000 / 9001。
- 密码强制注入，未设置时 Compose 直接报错。
- `data/minio/` 已被 `.gitignore` 排除。
- `/health` 新增 `object_storage` / `object_storage_details`（附加字段，旧字段不变）。

---

## 7. 种子 CLI

```bash
export MINIO_ENABLED=true
export MINIO_ENDPOINT=127.0.0.1:9000
export MINIO_ACCESS_KEY=eae
export MINIO_SECRET_KEY='<local-password>'
export MINIO_BUCKET=eae-reports
python -m src.storage.seed
```

成功输出：

```text
object storage seed ok: bucket=eae-reports
```

未配置时返回非零退出码，不打印凭据。

---

## 8. 改动清单

### 8.1 新增文件

| 文件 | 作用 |
| --- | --- |
| `src/storage/__init__.py` | 对象存储包入口 |
| `src/storage/object_store.py` | MinIO 封装、工厂、确定性 key |
| `src/storage/seed.py` | 创建 bucket 的 CLI |
| `alembic/versions/0005_report_object_storage.py` | `reports.object_key` 迁移 |
| `tests/unit/test_report_objects.py` | 14 条 hermetic 单测 |
| `tests/integration/test_report_objects.py` | 4 条真实 PG 测试 + 1 条可选 live MinIO |
| `docs/upgrade/PHASE1_7_REPORT.md` | 本报告 |

### 8.2 修改文件

| 文件 | 改动 |
| --- | --- |
| `src/core/config_loader.py` | `ObjectStorageSettings` 与 `Settings.object_storage` |
| `config/settings.yaml` | `object_storage` 配置段 |
| `.env.example` | MinIO 启用、凭据、端口 |
| `src/db/models.py` | `ReportRecord.object_key` |
| `src/db/repositories/report_repository.py` | 读写 `object_key` |
| `src/api/routes/reports.py` | 上传、对象优先读取、回退 |
| `src/api/main.py` | `/health` 增加对象存储状态 |
| `docker/docker-compose.yml` | 启用 MinIO 服务 |
| `pyproject.toml` / `requirements.txt` | 声明 `minio==7.2.20` |
| `README.md` | Phase 1.7 启用与回退说明 |
| `tests/integration/test_postgres_infra.py` | head 断言 `0005` |
| `tests/integration/test_task_report_persistence.py` | `reports` 列断言增加 `object_key` |

### 8.3 未修改

- 报告 URL、响应模型、下载文件名。
- Task / Audit / Auth 的既有契约。
- LangGraph、SSE 事件。
- 默认关闭时的内存 / PostgreSQL 行为。

---

## 9. 验证结果

### 9.1 单元测试

```powershell
$env:PYTHONPATH=(Get-Location).Path
python -m pytest tests/unit -q
```

结果：**718 passed**（Phase 1.6 基线 704 + Phase 1.7 新增 14），1 条第三方 LangGraph 弃用警告。

覆盖：

- `ObjectStorageSettings` 默认关闭、凭据完整性、环境变量覆盖。
- MinIO bucket 自动创建、上传 / 读取、缺失对象返回 `None`。
- 工厂：关闭 / 启用但凭据不全 / 启用且完整。
- 报告上传后写入 `object_key`，下载优先对象正文。
- 上传失败回退数据库正文。
- 读取失败回退数据库正文。
- `object_key` 缺失时使用确定性 key。
- 未启用对象存储时行为不变。

### 9.2 真实 PostgreSQL 集成

```powershell
$env:POSTGRES_INTEGRATION='1'
$env:POSTGRES_ENABLED='true'
$env:POSTGRES_HOST='127.0.0.1'
$env:POSTGRES_PORT='55432'
$env:POSTGRES_DB='eae_test'
$env:POSTGRES_USER='eae'
$env:POSTGRES_PASSWORD='<本地测试密码>'
python -m pytest tests/integration/test_postgres_infra.py tests/integration/test_task_report_persistence.py tests/integration/test_auth_rbac.py tests/integration/test_report_objects.py -q
```

结果：**45 passed, 1 skipped**。

- Phase 1.1–1.6 基线 41 条全部通过。
- Phase 1.7 新增 4 条通过：
  1. `object_key` 列存在；降级到 `0004` 删除该列，再升级恢复。
  2. 上传后 key 写入 PostgreSQL；清空内存模拟重启后，详情 / 下载从对象存储读取。
  3. 对象缺失时回退数据库 Markdown。
  4. 对象存储故障不影响报告生成。
- 1 条 skipped：live MinIO 测试需要 `MINIO_INTEGRATION=1` 与可达的 MinIO 服务。

### 9.3 API / SSE 冒烟

```powershell
python -m pytest tests/unit/test_phase6_api_routes.py tests/unit/test_phase6_sse.py tests/unit/test_phase6_stream_evidence.py -q
```

结果：**43 passed**。

### 9.4 静态检查

```powershell
python -m ruff check src tests alembic
```

结果：**All checks passed!**

### 9.5 Alembic

```text
python -m alembic current
0005_report_object_storage (head)

python -m alembic check
No new upgrade operations detected.
```

### 9.6 Compose 配置

```powershell
$env:POSTGRES_PASSWORD='<local>'
$env:MINIO_ROOT_PASSWORD='<local>'
docker compose -f docker/docker-compose.yml config
```

结果：解析出 `postgres` 与 `minio` 两个服务，MinIO 端口 9000 / 9001、数据卷与健康检查均正确。

---

## 10. 真实 MinIO 验证状态（诚实记录）

### 10.1 阻塞

本机执行：

```text
docker pull minio/minio:latest
```

失败：

```text
failed to resolve reference "docker.io/minio/minio:latest":
dial tcp 103.252.115.221:443: connectex: A connection attempt failed
because the connected party did not properly respond ...
```

本机也没有本地 MinIO 镜像或 `minio` 服务端可执行文件。

### 10.2 因此没有声称完成的部分

- **没有**真实启动 MinIO 容器。
- **没有**对真实 MinIO 执行 bucket 创建、上传、下载。
- 相关测试使用 fake store；真实 PostgreSQL 用于验证 `object_key` 迁移与重启式读取。
- live MinIO 测试保留为 `MINIO_INTEGRATION=1` 的可选用例，当前跳过。

### 10.3 已完成的替代验证

- MinIO 客户端封装使用 fake S3 client 验证请求参数、bucket 创建、正文读写与缺失对象处理。
- 报告路由在真实 PostgreSQL 上验证 object key 持久化与回退。
- Compose 文件通过 `docker compose config` 语法 / 变量校验。

网络恢复后执行：

```bash
docker compose -f docker/docker-compose.yml up -d minio
export MINIO_INTEGRATION=1
python -m pytest tests/integration/test_report_objects.py -q
```

即可补齐真实 MinIO 验收。

---

## 11. 兼容性、安全与限制

### 11.1 兼容性核对

| 兼容项 | 验证方式 | 结果 |
| --- | --- | --- |
| 默认 `MINIO_ENABLED=false` | 单测 / 718 全量单测 | 通过 |
| 报告 URL / 字段 / 下载 | 43 条 API/SSE 冒烟 + 报告单测 | 通过 |
| PostgreSQL 报告持久化 | 45 条真实 PG 集成 | 通过 |
| Task / Audit / Auth | 既有集成测试 | 通过 |
| Alembic 旧迁移 | `0001`–`0004` 未修改 | 通过 |
| 新增依赖 | 仅 `minio==7.2.20`（对象存储所需） | 已声明 |

### 11.2 安全要点

- MinIO 凭据只从环境变量读取，不写入仓库、YAML 或日志。
- Compose 强制要求 `MINIO_ROOT_PASSWORD`，无弱默认密码。
- 报告对象 key 只由服务端生成，不使用用户输入拼接路径。
- 对象读取失败不返回 MinIO 内部错误，只回退正文。
- `data/minio/` 已忽略，不提交对象数据。

### 11.3 遗留问题与限制

1. **真实 MinIO 未验收**：受网络限制镜像无法拉取；需网络恢复后补跑 live 测试。
2. **双写而非单一来源**：Markdown 在 PostgreSQL 与 MinIO 各存一份，存储成本翻倍；后续可在对象存储稳定后移除数据库正文。
3. **无对象版本 / 生命周期**：未实现版本控制、过期删除、归档。
4. **无加密 / 病毒扫描**：依赖部署层的 bucket 策略与扫描服务。
5. **无多 bucket 租户隔离**：单 bucket + 确定性 key；部门隔离尚未实现。
6. **同步上传**：报告生成请求内同步上传，MinIO 慢时会增加延迟；后续可异步化。
7. **无补偿**：上传失败的报告不会在恢复后自动补传；可按 `object_key IS NULL` 做后台对账。
8. **`/health` 仅在启用时探测 MinIO**：默认关闭时显示 `not configured`，不会主动连接。

---

## 12. 是否具备进入下一阶段的条件

### 12.1 结论

**代码与 PostgreSQL 侧具备进入下一阶段的条件；真实 MinIO 服务验收仍有一个已记录的环境阻塞。**

理由：

- 对象存储写入 / 读取 / 回退 / 迁移均有单测与真实 PostgreSQL 集成覆盖。
- 默认关闭，718 条单测、45 条真实 PG 集成、43 条 API/SSE 冒烟全部通过。
- `alembic current` 为 `0005`，`alembic check` 无差异。
- 未改变既有报告 URL / 响应 / 下载语义。
- 唯一缺口是 Docker Hub 不可达导致真实 MinIO 容器未启动，已明确记录而非用假服务冒充。

### 12.2 下一阶段建议

1. **网络恢复后补跑 live MinIO 验收**（`MINIO_INTEGRATION=1`）。
2. **部门数据隔离**：为 Task / Report / Audit 增加 `owner_id` / `department_id`，并确定 DuckDB 数据域口径。
3. **报告对象对账 / 异步上传**：`object_key IS NULL` 的报告补传，上传移出请求线程。
4. **Redis**：任务队列 / 缓存，需先确定消费方。
5. **前端登录与权限**：`/login`、token 存储、401 刷新 / 跳转。

### 12.3 停止点

按用户指示，本阶段完成后不再等待确认，直接进入下一阶段。
