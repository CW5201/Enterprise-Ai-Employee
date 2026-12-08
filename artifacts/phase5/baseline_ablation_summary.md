# Phase 5 — Baseline + Component Ablation (offline harness)

Columns are the spec's per-layer metrics; latency is P95 ms.

| system | success | ans-exact | route | tool F1 | plan EM | evidence | p95 | llm calls |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| A_full | 0.331 | 0.333 | 0.381 | 0.392 | 0.333 | 0.355 | 226 | 3.4 |
| B_no_verification | 0.331 | 0.333 | 0.381 | 0.392 | 0.333 | 0.355 | 213 | 3.4 |
| C_static_no_verification | 0.008 | 0.333 | 0.329 | 0.010 | 0.010 | 0.364 | 216 | 2.4 |
| B4_rule_routing | 0.435 | 0.225 | 0.421 | 0.458 | 0.390 | 0.362 | 197 | 2.4 |
| abl_w_dynamic_routing | 0.008 | 0.333 | 0.329 | 0.010 | 0.010 | 0.364 | 234 | 2.4 |
| abl_w_kg | 0.331 | 0.333 | 0.381 | 0.392 | 0.333 | 0.355 | 232 | 3.4 |
| abl_w_hybrid_retrieval | 0.331 | 0.308 | 0.381 | 0.392 | 0.333 | 0.355 | 227 | 3.4 |
| abl_w_reranker | 0.331 | 0.333 | 0.381 | 0.392 | 0.333 | 0.355 | 228 | 3.4 |
| abl_w_verification | 0.331 | 0.333 | 0.381 | 0.392 | 0.333 | 0.355 | 216 | 3.4 |
| B1_llm_only | 0.000 | 0.358 | 0.094 | 0.010 | 0.010 | 0.010 | 0 | 1.0 |
