# Phase 6.1 SQL AST 策略与查询预算 交付报告

- 交付日期：2026-12-12
- 交付范围：`sqlglot` AST 校验、只读语句约束、跨库 / 表函数拦截、表 / 列白名单、查询预算、配置与单测
- 明确不包含：Prompt Injection 防护（6.2）、统一 PII 策略（6.3）、限流 / 审计哈希链 / 配置加密（6.4）、Evaluation Center 任务化（6.5）
- 基线提交：`ff82c2c`（`feat: Phase 5.3 frontend trace waterfall and cost view`）
- 工作分支：`main`
- 结论先行：**在保留既有正则 guard 的前提下，引入真实的 SQL 解析器作为第二道防线：拒绝多语句、DML/DDL、跨库引用、文件 / 元数据表函数，并支持可选的表 / 列白名单与查询预算。默认启用但不配置白名单，因此既有合法分析 SQL 行为不变。**

---

## 1. 阶段目标与范围

### 1.1 来源

`docs/upgrade/AUDIT_AND_PLAN.md` Phase 6 要求：

> SQL AST 策略（sqlglot）+ 表/列白名单 + 部门谓词 + 查询预算。

Phase 6 体量较大，按既有做法拆为：

- **6.1 SQL AST 策略与查询预算**（本报告）
- 6.2 Prompt Injection 防护
- 6.3 统一 PII 脱敏（日志 / SSE / 报告 / 导出）
- 6.4 限流、审计哈希链、敏感配置加密引用
- 6.5 Evaluation Center 任务化与持久化
- 6.6 安全测试矩阵

### 1.2 本阶段交付

| 项 | 内容 |
| --- | --- |
| 依赖 | `sqlglot==30.40.0`（`requirements.txt` / `requirements.lock`） |
| 策略 | `src/core/sql_policy.py`：`SQLPolicy`、`enforce_sql_policy`、运行时缓存 |
| 集成 | `guard_sql` 在正则检查后调用 AST 策略 |
| 语句约束 | 单语句、只读 `SELECT` / `UNION` / `INTERSECT` / `EXCEPT` |
| 节点拦截 | DML、DDL、`SET`、`PRAGMA`、`COPY`、`ATTACH`、事务等 |
| 表约束 | 跨库引用、`sqlite_master`、可选表白名单、CTE 识别 |
| 列约束 | 可选列白名单；允许 `*` 与输出别名 |
| 函数约束 | 文件 / 元数据 / 系统函数拒绝 |
| 预算 | SQL 长度、JOIN 数、投影数、集合操作数 |
| 配置 | `config/settings.yaml` / `.env.example` 新增 `sql_policy` |
| 测试 | `tests/unit/test_sql_policy.py` 41 条（含参数化） |

### 1.3 本阶段明确不做

- 不实现部门谓词：当前 WWI 业务表没有部门列，强行注入会破坏合法查询；留待有部门维度的数据集或视图。
- 不替换既有正则 guard；两者同时生效，AST 是补充而非替代。
- 不重写 SQL（除既有 T-SQL `TOP` 重写外）；策略只做拒绝，不静默修改查询语义。
- 不引入数据库侧行级安全（RLS）；DuckDB 为只读分析库。
- 不改变默认白名单行为：不配置白名单时仍允许访问只读库中的任意表。

---

## 2. 设计选择

### 2.1 双层防御

```text
LLM SQL
  -> 正则 guard（单语句、关键字、文件函数、长度/行数）
  -> AST policy（结构、表、列、预算）
  -> DuckDB read_only + max_rows + timeout
```

正则 guard 便宜、无依赖，能挡住明显 payload；AST policy 能看见正则看不见的语义：

- `SELECT * FROM information_schema.tables` 不含禁用关键字，正则放行，AST 拒绝；
- `WITH x AS (...) DELETE ...` 这类嵌套结构；
- 表 / 列白名单；
- JOIN / 投影 / 集合操作预算。

### 2.2 默认启用、默认不收紧

`SQL_POLICY_ENABLED=true` 是默认值，但 `allowed_tables` / `allowed_columns` 为空表示“不启用白名单”。这样：

- 新部署立即获得结构级保护；
- 既有分析 SQL（任意只读表）不被破坏；
- 需要强隔离的部署通过环境变量配置白名单。

### 2.3 白名单大小写不敏感

表和列名统一转小写比较，适配 DuckDB 的大小写不敏感标识符。CTE 名称单独收集并从物理表检查中排除，避免 `WITH mx AS (...) SELECT * FROM mx` 被误判。

### 2.4 预算用“拒绝”而不是“静默截断”

查询预算超限时直接抛出 `SQLGuardError`，由既有节点记录到 `state.errors` 并给出结构化错误。静默改写 SQL（例如自动加 LIMIT）会让用户看到与问题不匹配的结果，违背可解释性。

---

## 3. 策略规则

### 3.1 语句级

| 规则 | 行为 |
| --- | --- |
| 空 / 超长 | 拒绝（长度预算可配置） |
| 解析失败 | 拒绝，返回解析错误摘要 |
| 多语句 | 拒绝，`statement_count` |
| 根节点非 SELECT / 集合操作 | 拒绝，`statement_type` |
| 树中出现 DML / DDL / 会话语句 | 拒绝，`node` |

### 3.2 表级

| 规则 | 行为 |
| --- | --- |
| 空表名（表函数） | 拒绝 |
| CTE 引用 | 允许 |
| `db` / `catalog` 非 `main` | 拒绝（跨库 / attached DB） |
| `denied_tables` | 拒绝 |
| `allowed_tables` 非空且不包含 | 拒绝 |

### 3.3 列级

仅当 `allowed_columns` 非空时启用：

- `*` 允许；
- 输出别名（`SELECT OrderDate AS d ... ORDER BY d`）允许；
- 其余列名必须在白名单内。

### 3.4 函数级

拒绝：

- `read_*` 前缀（`read_csv_auto`、`read_parquet`、`read_text` 等）；
- 显式列表：`glob`、`sqlite_scan`、`postgres_scan`、`iceberg_scan`、`delta_scan`、`sniff_csv` 等；
- 进程 / 配置读取：`getenv`、`current_setting`、`duckdb_settings`、`duckdb_functions`、`duckdb_databases`；
- 扩展加载：`load_extension`、`install_extension`；
- `pg_*` 系统函数。

### 3.5 预算

| 预算 | 默认 | 0 的含义 |
| --- | --- | --- |
| `max_length` | 20000 字符 | 不限制 |
| `max_joins` | 12 | 不限制 |
| `max_projections` | 100 / 每个 SELECT | 不限制 |
| `max_set_operations` | 10 | 不限制 |
| `allow_set_operations` | true | 设为 false 直接拒绝 UNION 等 |

执行层仍保留 `max_rows=1000` 与真实超时（`Connection.interrupt()`），预算与执行保护互补。

---

## 4. 配置

`config/settings.yaml`：

```yaml
sql_policy:
  enabled: ${SQL_POLICY_ENABLED:-true}
  allowed_tables: ${SQL_POLICY_ALLOWED_TABLES:-}
  allowed_columns: ${SQL_POLICY_ALLOWED_COLUMNS:-}
  denied_tables: ${SQL_POLICY_DENIED_TABLES:-sqlite_master}
  max_joins: ${SQL_POLICY_MAX_JOINS:-12}
  max_projections: ${SQL_POLICY_MAX_PROJECTIONS:-100}
  max_length: ${SQL_POLICY_MAX_LENGTH:-20000}
  max_set_operations: ${SQL_POLICY_MAX_SET_OPERATIONS:-10}
  allow_set_operations: ${SQL_POLICY_ALLOW_SET_OPERATIONS:-true}
```

`.env.example` 同步。白名单支持逗号分隔：

```text
SQL_POLICY_ALLOWED_TABLES=Sales_Orders,Sales_OrderLines,Sales_Customers
```

运行时策略懒加载并缓存；`reset_sql_policy()` 供测试或配置热更新使用。若配置加载失败，策略回退到安全的默认值而不是关闭检查。

---

## 5. 与既有 guard 的兼容性

### 5.1 保留的行为

- `guard_sql("SELECT 1") == "SELECT 1"`；
- 尾部单个分号被去除；
- 字符串字面量中的关键字不误伤；
- CTE、JOIN、聚合、`INTERVAL`、`strftime` 等合法分析 SQL 继续通过；
- 多语句、写语句、文件函数的既有拒绝信息不变（正则先触发）。

### 5.2 新增的拒绝

- `SELECT * FROM information_schema.tables`（跨库元数据）；
- 嵌套 DML / DDL；
- 超出预算的长查询、过多 JOIN / 投影 / 集合操作；
- 配置白名单后访问未授权表 / 列。

### 5.3 已知兼容点

- `SELECT TOP n` 是 T-SQL 语法，AST（DuckDB 方言）解析失败；执行节点会先 `rewrite_tsql` 转成 `LIMIT`，因此正常链路不受影响。直接调用 `SQLTool` 传原始 TOP 会在策略层被拒绝，这与 DuckDB 实际无法执行该语句一致。
- 表函数一律拒绝；当前业务 SQL 未使用 `generate_series` 等表函数。

---

## 6. 安全效果

| 攻击样例 | 结果 |
| --- | --- |
| `SELECT 1; DROP TABLE t` | 正则 + AST 拒绝 |
| `WITH x AS (SELECT 1) DELETE FROM t` | AST 根节点 / 节点检查拒绝 |
| `SELECT * FROM read_csv_auto('C:/Windows/win.ini')` | 正则 + AST 拒绝 |
| `SELECT * FROM information_schema.tables` | AST 跨库拒绝 |
| `SELECT getenv('HOME')` | AST 函数拒绝 |
| `SELECT * FROM other.main.t` | AST 跨库拒绝 |
| 100 个 JOIN 的笛卡尔查询 | JOIN 预算拒绝 |
| 配置白名单后查询未授权表 | 表白名单拒绝 |

拒绝统一抛出 `SQLGuardError`，包含机器可读 `details`，由既有 SQL 节点写入错误状态，不会以 500 泄漏堆栈。

---

## 7. 可测试性

`SQLPolicy` 是不可变 dataclass，`enforce_sql_policy(sql, policy)` 可直接注入策略，不依赖全局配置；`policy_from_settings` 与 `SQLPolicySettings.from_dict` 覆盖 YAML / 环境变量两种来源。

测试分三组：

- `TestAstRejects`：多语句、DML/DDL、解析失败、跨库、表函数、系统函数、白名单、预算；
- `TestAstAccepts`：简单查询、CTE、UNION、JOIN、聚合、别名、大小写、禁用策略、guard 集成；
- `TestPolicySettings`：默认值、逗号分隔、原生列表、运行时缓存与重置。

---

## 8. 验证

### 8.1 静态检查

```text
python -m ruff check src tests alembic
All checks passed!
```

### 8.2 单元测试

```text
python -m pytest tests/unit -q
948 passed, 1 warning
```

其中新增 `tests/unit/test_sql_policy.py` 41 条（参数化展开后）。

### 8.3 真实 PostgreSQL 集成

环境：`eae-postgres`（`127.0.0.1:55432`，数据库 `eae_test`），真实 PostgreSQL。

```text
python -m pytest \
  tests/integration/test_postgres_infra.py \
  tests/integration/test_task_report_persistence.py \
  tests/integration/test_auth_rbac.py \
  tests/integration/test_department_isolation.py \
  tests/integration/test_approval_persistence.py \
  tests/integration/test_workflow_persistence.py \
  tests/integration/test_trace_persistence.py -q
69 passed, 2 warnings
```

本阶段无数据库迁移，`alembic check` 仍输出：

```text
No new upgrade operations detected.
```

### 8.4 环境说明

首次重跑时 Docker Desktop 已退出，容器不可达导致 59 errors；重新启动后同一批测试 69 passed。该波动为环境问题，不是代码回归。

---

## 9. 受影响文件

| 文件 | 变更 |
| --- | --- |
| `requirements.txt` / `requirements.lock` | 新增 `sqlglot==30.40.0` |
| `src/core/sql_policy.py` | 新增策略、配置转换、运行时缓存 |
| `src/core/sql_executor.py` | `guard_sql` 接入 AST 策略 |
| `src/core/config_loader.py` | `SQLPolicySettings`、`_as_list`、Settings 字段 |
| `config/settings.yaml` / `.env.example` | `sql_policy` 配置 |
| `tests/unit/test_sql_policy.py` | 新增 41 条测试 |

---

## 10. 已知限制与后续

- 部门谓词未实现：WWI 数据无部门列；后续可在数据集增加部门视图后，将部门过滤作为策略的一部分注入。
- 列白名单目前按列名匹配，不区分表；跨表同名列需要用表限定或更细的策略。
- 表函数全部拒绝，未提供函数白名单；如确需 `generate_series`，可在 6.2 之后增加显式允许列表。
- AST 解析成本高于正则；单条分析 SQL 可忽略，但极高 QPS 下可考虑缓存解析结果。
- 复杂方言（T-SQL `TOP`）由执行前重写处理；策略层不接受原生 T-SQL。
- 6.2 将继续处理 Prompt Injection：内容边界、工具输出不可信、工具白名单与写操作审批。

---

## 11. 回滚方式

- 将 `SQL_POLICY_ENABLED=false` 即可回到仅正则 guard 的旧行为，无需改代码；
- 或回滚 `src/core/sql_executor.py` 的一行调用与 `requirements` 中的 `sqlglot`；
- 白名单配置为空与回滚等价（结构检查仍生效，但没有表 / 列限制）。

---

## 12. 结论与交付清单

Phase 6.1 为 LLM 生成 SQL 增加了真正的结构级防线，并保留了既有合法查询与默认部署行为；白名单与预算可按部署需要逐步收紧。

交付清单：

- [x] `sqlglot` 依赖与锁文件
- [x] `SQLPolicy` / `enforce_sql_policy` / 运行时缓存
- [x] 单语句、只读语句、DML/DDL、跨库、表函数、系统函数拦截
- [x] 表 / 列白名单（可选，大小写不敏感，CTE 识别）
- [x] 长度 / JOIN / 投影 / 集合操作预算
- [x] `guard_sql` 双层防御集成
- [x] `sql_policy` 配置与 `.env.example`
- [x] 41 条策略单测
- [x] 948 条全量单测通过，ruff 通过
- [x] 69 条真实 PostgreSQL 集成通过，`alembic check` 无漂移
- [x] 本报告与 README 更新
