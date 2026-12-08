# data/ — 数据层

数字员工使用的**业务数据、知识库、评估数据和数据库 Schema**。

| 子目录 | 职责 | 是否进 Git |
|---|---|---|
| `knowledge_base/` | 企业非结构化知识文档（人事、财务、运营、安全、业务），是 RAG 的唯一语料来源 | ✅（全部为合成语料 synthetic） |
| `schemas/` | 企业数据库 Schema、数据字典、Text-to-SQL Few-shot，是 SQL 生成的结构依据 | ✅ |
| `synthetic/` | 任务生成、Ground Truth 生成、受控数据扩充脚本（当前仅为占位） | ✅ |
| `eval/enterprise_tasks.jsonl` | 统一评估集（480 条企业任务，Phase 5 已构建） | ✅（Phase 5 入库） |
| `raw/` | 第三方原始数据下载区（如 WWI T-SQL DDL） | ❌（本地下载，`.gitignore` 忽略） |
| `runtime/` | 运行时数据库（`wwi.duckdb`）、向量索引等构建产物 | ❌（`.gitignore` 忽略） |
| `duckdb/` | DuckDB 业务库（旧版） | ❌（`.gitignore` 忽略） |

## 数据来源与合成数据红线

- **不伪造真实企业内部数据。** `knowledge_base/` 使用公开企业手册 / 政策 / 规范文档，
  统一定义为 *Public Enterprise Policy Corpus*，绝不声称其来自某家真实企业的内部；
  合成文档头部已显式标注"非真实企业制度"。
- **业务数据来自公开示例库**：WideWorldImporters（微软公开示例库）提供基础/维度表；
  `Sales_*`、`Purchasing_Suppliers`、`Warehouse_StockItems` 等事实表由 AdventureWorks OLTP
  （同样是微软公开示例库）经 `scripts/import_adventureworks.py` 映射导入，行数与官方 CSV 一致。
  两者都是公开示例数据，**不代表任何真实企业**，统计结论只能用于流程验证。
- **运行时数据库可重建**（`data/runtime/wwi.duckdb` 被 `.gitignore` 忽略）：
  1. `python scripts/import_wwi.py` 导入 WWI DDL / 种子 / 维度数据；
  2. 将 AdventureWorks OLTP CSV 放入 `data/downloads/aw-oltp/`（官方安装脚本 zip 内的 CSV）；
  3. `python scripts/import_adventureworks.py` 重建业务表并刷新 `data/schemas/*.yaml`。
  重建后 `Sales_Orders` = 31,465、`Sales_OrderLines` = 121,317、`Sales_Customers` = 19,820、
  `Warehouse_StockItems` = 504、`Purchasing_Suppliers` = 104（Phase 0 实测，2026-12-01）。
- **评估 artifacts 可重建**（`artifacts/` 大部分被 `.gitignore` 忽略）：
  `python scripts/run_enterprise_ablation.py --offline` 生成
  `artifacts/phase5/baseline_ablation_summary.json`；该 JSON 已显式入库以支撑
  `GET /api/evaluation/summary`。
- **第三方 Benchmark**（Spider / BIRD / HotpotQA / BFCL / ToolBench / GAIA）只按原许可证使用，
  不打包重新授权。

详见 `docs/DATASET.md` 与 `THIRD_PARTY_LICENSES.md`。

## Ground Truth 规则

Ground Truth 只能来自：
1. 真实数据库查询结果；
2. 公开文档原文；
3. 明确记录的生成规则。

禁止手工臆造答案，禁止手填任何未经实验得到的指标数值。
