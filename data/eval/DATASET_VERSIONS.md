# Evaluation dataset versions and calibration record

Phase 0 calibration (2026-11-30). This file is the traceability record for the
two datasets that had documented/actual count drift. The raw pre-Phase-0
snapshots are stored unchanged under `data/eval/archive/phase0_20261130/`.

## Dedupe rule

1. **A record ID must be unique.** An ID identifies one question and its ground
   truth; two different questions must never share an ID.
2. **Identical records** (all fields equal) are collapsed to one, keeping the
   first occurrence.
3. **Content-distinct records with a colliding ID** are *not* duplicates. They
   are real questions, so they are kept and the later occurrence is renumbered
   to the next free sequential ID. No question, answer or ground truth is
   rewritten.
4. A raw snapshot hash is recorded before and after every repair so the change
   is auditable.

No sample was added, removed or invented during this calibration.

## `enterprise_tasks.jsonl`

| field | raw snapshot (pre-Phase-0) | current (post-calibration) |
|---|---|---|
| rows | 480 | 480 |
| unique IDs | 480 | 480 |
| content-duplicate groups | 0 | 0 |
| ID range | `ent-0001` … `ent-0480` | `ent-0001` … `ent-0480` |
| SHA-256 | `9b41ff7cb46329ea1d0b61fbbb7c58cd01f806a31bc04a35723c0e018e9d3ca5` | `9b41ff7cb46329ea1d0b61fbbb7c58cd01f806a31bc04a35723c0e018e9d3ca5` |
| size (bytes) | 343391 | 343391 |

Finding: the file was already internally consistent (480 unique records, no
duplicates). The documented figure **487 was a planning target**, not the
actual generated count. The generator expands a set of data-dependent pools
(customer / supplier / stock-item IDs read from the live DuckDB), so the final
count is whatever those pools yield. `scripts/build_enterprise_tasks.py` now
uses `~480` in its comment. All dataset documentation was corrected from 487
to **480**; the file itself was not modified.

> Limitations: Phase 5 metric tables were produced before this calibration.
> The `artifacts/phase5/` outputs are not present in this checkout, so those
> numbers cannot be re-derived here. They are retained as historical results
> on the same task file and are explicitly marked as not re-verified in Phase 0.

## `kg_eval.jsonl`

| field | raw snapshot (pre-Phase-0) | current (post-calibration) |
|---|---|---|
| rows | 63 | 63 |
| unique IDs | 58 | **63** |
| SHA-256 | `d5951a29fdaef6e40322ed8d9dcba6384ac98fa1bdeda977162df1a14d651993` | `e583afc6a8de9109d7e0b121a3dbc80a398bfa5497d14e012f06c193b61896c2` |
| size (bytes) | 25093 | 25156 |

Finding: 63 rows but only 58 unique IDs. The duplicates were **ID collisions,
not duplicate content** — lines 59–63 reused `kg-rq-006` … `kg-rq-010` for five
different questions appended after the original 58-task set.

Renumber map (content unchanged, only `id` rewritten):

| line | old ID | new ID | question |
|---:|---|---|---|
| 59 | `kg-rq-006` | `kg-rq-059` | Which customer has ID 99999? |
| 60 | `kg-rq-007` | `kg-rq-060` | What are the names of suppliers who supplied items sold in orders placed in January 2024? |
| 61 | `kg-rq-008` | `kg-rq-061` | Which stock items have unit price between 10.0 and 20.0? |
| 62 | `kg-rq-009` | `kg-rq-062` | What is the total number of distinct buying groups? |
| 63 | `kg-rq-010` | `kg-rq-063` | Which employee hired the supplier with ID 4? |

The first 58 tasks are byte-for-byte unchanged apart from line endings. The
Phase 2.4 `58 任务 / exact match 0.2931` result therefore remains valid **for
that 58-task subset**. The five appended tasks are now addressable under their
own IDs and are not counted in the historical metric.

## Reproduce the checks

```bash
python scripts/build_enterprise_tasks.py --check   # GT drift check (needs wwi.duckdb)
python scripts/run_kg_eval.py                      # KG evaluation over the current file
```
