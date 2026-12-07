"""Phase 0.6 evaluation — deterministic intent, KG planner and routing metrics.

Usage::

    python scripts/eval_phase06_kg.py
    python scripts/eval_phase06_kg.py --output docs/upgrade/phase06_eval_results.json

The script evaluates the *deterministic* lanes only:

- ``classify_by_rules``   -> intent accuracy on samples with a rule expectation;
- ``KGQueryPlanner.plan`` -> template selection / refusal accuracy;
- ``TaskRouterNode``      -> route accuracy for rule-lane samples.

Samples whose ``expected_intent`` is null are LLM-lane samples; they are
counted but excluded from accuracy (never silently dropped).  Every failure
is printed with its reason — successful cases alone are not reported.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

from src.core.kg_planner import KGQueryPlanner  # noqa: E402
from src.core.state import make_state  # noqa: E402
from src.nodes.intent_understanding import classify_by_rules  # noqa: E402
from src.nodes.task_router import TaskRouterNode  # noqa: E402

_DATASET = _PROJECT_ROOT / "data" / "eval" / "phase06_kg_tasks.jsonl"


def _load() -> list[dict[str, Any]]:
    with _DATASET.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _planned_templates(result: Any) -> list[str]:
    if result.plan is None:
        return []
    return [step.template_id for step in result.plan.steps]


def _route_for(question: str, intent: str, confidence: float) -> str:
    router = TaskRouterNode(
        llm=MagicMock(),
        kg_planner=KGQueryPlanner(),
        min_confidence=0.3,
    )
    state = make_state(question)
    state.update({"intent": intent, "confidence": confidence})
    return str(router.run(state)["route"])


def evaluate() -> dict[str, Any]:
    records = _load()
    planner = KGQueryPlanner()
    failures: list[dict[str, Any]] = []

    intent_total = 0
    intent_correct = 0
    intent_deferred = 0

    plan_total = 0
    plan_correct = 0
    status_counter: Counter[str] = Counter()
    selected_templates: Counter[str] = Counter()

    route_total = 0
    route_correct = 0
    route_skipped = 0

    for record in records:
        question = str(record["question"])
        expected_intent = record.get("expected_intent")
        actual_rule = classify_by_rules(question)
        actual_intent = actual_rule[0] if actual_rule else None

        if expected_intent is None:
            intent_deferred += 1
        else:
            intent_total += 1
            if actual_intent == expected_intent:
                intent_correct += 1
            else:
                failures.append({
                    "id": record["id"], "stage": "intent", "question": question,
                    "expected": expected_intent, "actual": actual_intent,
                })

        expected_status = record.get("expected_plan_status")
        if expected_status != "not_applicable":
            plan_total += 1
            result = planner.plan(question)
            status_counter[result.status] += 1
            templates = _planned_templates(result)
            for template in templates:
                selected_templates[template] += 1
            if result.status == "planned":
                ok = (
                    expected_status == "planned"
                    and templates == list(record.get("expected_templates") or [])
                )
            elif result.status == "rejected":
                ok = (
                    expected_status == "rejected"
                    and result.error_code == record.get("expected_error_code")
                )
            else:
                ok = expected_status == result.status
            if ok:
                plan_correct += 1
            else:
                failures.append({
                    "id": record["id"], "stage": "plan", "question": question,
                    "expected": f"{expected_status}:{record.get('expected_templates') or ''}"
                    + (f":{record.get('expected_error_code')}" if expected_status == "rejected" else ""),
                    "actual": f"{result.status}:{templates}"
                    + (f":{result.error_code}" if result.status == "rejected" else ""),
                    "reason": result.reason,
                })

        if expected_intent is None or actual_intent is None:
            route_skipped += 1
            continue
        confidence = 0.95 if actual_intent in ("data_query", "knowledge_query") else 0.9
        route_total += 1
        actual_route = _route_for(question, actual_intent, confidence)
        if actual_route == record.get("expected_route"):
            route_correct += 1
        else:
            failures.append({
                "id": record["id"], "stage": "route", "question": question,
                "expected": record.get("expected_route"), "actual": actual_route,
            })

    catalog = {entry["id"] for entry in planner.template_catalog()}
    unselected = sorted(catalog - set(selected_templates))
    coverage = {
        "planner_templates": len(catalog),
        "selected_distinct": len(selected_templates),
        "coverage_ratio": round(len(selected_templates) / len(catalog), 4),
        "selected_counts": dict(sorted(selected_templates.items())),
        "unselected": unselected,
    }

    return {
        "dataset": str(_DATASET.relative_to(_PROJECT_ROOT)),
        "dataset_version": records[0].get("dataset_version") if records else "",
        "samples": len(records),
        "intent": {
            "evaluated": intent_total,
            "correct": intent_correct,
            "accuracy": round(intent_correct / intent_total, 4) if intent_total else 0.0,
            "deferred_to_llm_lane": intent_deferred,
        },
        "plan": {
            "evaluated": plan_total,
            "correct": plan_correct,
            "accuracy": round(plan_correct / plan_total, 4) if plan_total else 0.0,
            "status_counts": dict(status_counter),
        },
        "route": {
            "evaluated": route_total,
            "correct": route_correct,
            "accuracy": round(route_correct / route_total, 4) if route_total else 0.0,
            "skipped": route_skipped,
        },
        "template_coverage": coverage,
        "planner_catalogue": planner.catalogue_status(),
        "failures": failures,
    }


def _markdown(report: dict[str, Any]) -> str:
    failures = report["failures"]
    lines = [
        f"# Phase 0.6 evaluation — {report['dataset_version']}",
        "",
        f"- dataset: `{report['dataset']}`",
        f"- samples: **{report['samples']}**",
        f"- intent accuracy (rule lane): **{report['intent']['correct']}/"
        f"{report['intent']['evaluated']} = {report['intent']['accuracy']:.2%}**; "
        f"deferred to LLM lane: {report['intent']['deferred_to_llm_lane']}",
        f"- plan accuracy: **{report['plan']['correct']}/"
        f"{report['plan']['evaluated']} = {report['plan']['accuracy']:.2%}**; "
        f"status={report['plan']['status_counts']}",
        f"- route accuracy: **{report['route']['correct']}/"
        f"{report['route']['evaluated']} = {report['route']['accuracy']:.2%}**; "
        f"skipped={report['route']['skipped']}",
        f"- template coverage: **{report['template_coverage']['selected_distinct']}/"
        f"{report['template_coverage']['planner_templates']} = "
        f"{report['template_coverage']['coverage_ratio']:.2%}**",
        f"- planner catalogue: {report['planner_catalogue']}",
        "",
        "## Failures",
        "",
    ]
    if not failures:
        lines.append("None.")
    else:
        for failure in failures:
            lines.append(
                f"- `{failure['id']}` [{failure['stage']}] {failure['question']} — "
                f"expected `{failure['expected']}`, got `{failure['actual']}`"
                + (f" ({failure['reason']})" if failure.get("reason") else "")
            )
    lines.append("")
    lines.append("## Unselected planner templates")
    lines.append("")
    lines.append(", ".join(report["template_coverage"]["unselected"]) or "None.")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    args = parser.parse_args()

    report = evaluate()
    text = json.dumps(report, ensure_ascii=False, indent=2) if args.json else _markdown(report)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
    sys.stdout.reconfigure(encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
