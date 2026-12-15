"""Background executor for Evaluation Center runs (Phase 6.5).

The API route creates a ``queued`` run row and returns immediately; this module
executes it in a daemon thread, reusing the Phase 5 harness so a task-ified run
produces exactly the same per-task scores and aggregate summary as
``scripts/run_enterprise_eval.py``.

Design rules:

- **Failures stay in the denominator.**  A task whose predictor raises is scored
  as a failed task with ``executor_error`` and is still stored.
- **Progress is observable.**  Counters are written while the run is executing,
  so ``GET /api/evaluation/runs/{id}`` shows real progress rather than a binary
  finished/not-finished state.
- **Offline mode is explicit.**  ``offline=true`` forces the deterministic
  offline LLM backend for the duration of the run and restores the previous
  environment afterwards.  In a deployment without a live model the client is
  offline anyway, so this is a no-op.
- **No caller-supplied dataset path.**  The route resolves the dataset from
  server-side configuration; this module only accepts the path already stored on
  the run row.
- **One run at a time.**  The process-local executor serialises runs so two
  benchmark jobs cannot fight over the same warm models / database connection.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.core.pii_redaction import redact_value
from src.evaluation.run_store import EvaluationRunStore, get_run_store

__all__ = [
    "execute_run",
    "make_predictor",
    "submit_run",
]

logger = logging.getLogger("eae.evaluation.executor")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_RUN_LOCK = threading.Lock()

#: Tasks between progress flushes; small runs update every task so the UI
#: shows smooth progress, large runs batch the writes.
_SMALL_RUN_TASKS = 25


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _resolve_dataset(path: str) -> Path:
    candidate = Path(path)
    return candidate if candidate.is_absolute() else _PROJECT_ROOT / candidate


def _failure_prediction(exc: BaseException) -> dict[str, Any]:
    message = f"{type(exc).__name__}: {exc}"
    return {
        "route": "",
        "tools": [],
        "order": [],
        "answer": "",
        "evidence": [],
        "verification": None,
        "guard": None,
        "any_error": True,
        "failure_categories": ["executor_error"],
        "errors": [message],
        "llm_calls": 0,
        "latency_ms": {"total_ms": 0.0},
    }


def make_predictor(system: str, *, offline: bool) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """Build the per-task predictor for *system* (Phase 5 harness)."""
    from scripts.run_enterprise_eval import make_task_predictor

    from src.evaluation.enterprise_systems import get_system

    return make_task_predictor(get_system(system), force_offline=offline)


def _progress_every(total: int) -> int:
    return 1 if total <= _SMALL_RUN_TASKS else 5


def _case_from_score(
    scored: dict[str, Any],
    *,
    case_index: int,
    created_at: str,
) -> dict[str, Any]:
    latency = (scored.get("latency_ms") or {}).get("total_ms")
    return redact_value(
        {
            "case_index": case_index,
            "task_id": str(scored.get("id", "")),
            "task_type": scored.get("task_type"),
            "difficulty": scored.get("difficulty"),
            "success": bool(scored.get("task_success")),
            "route_correct": bool(scored.get("route_correct")),
            "tool_f1": scored.get("tool_f1"),
            "answer_exact": bool(scored.get("answer_exact")),
            "any_error": bool(scored.get("any_error")),
            "latency_ms": float(latency) if latency is not None else None,
            "failure_categories": list(scored.get("failure_categories") or []),
            "expected": scored.get("expected") or {},
            "predicted": scored.get("predicted") or {},
            "errors": scored.get("errors") or [],
            "created_at": created_at,
        }
    )


def execute_run(
    run_id: str,
    *,
    store: EvaluationRunStore | None = None,
    predictor: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Execute one queued run synchronously and return the finished record.

    ``predictor`` is injectable so unit tests can exercise the progress /
    persistence path without building the real graph.  Production callers use
    :func:`submit_run`, which builds the Phase 5 predictor lazily.
    """
    from src.evaluation.enterprise_metrics import score_task, summarise

    store = store or get_run_store()
    run = store.get_run(run_id)
    if run is None:
        raise KeyError(f"evaluation run {run_id!r} does not exist")

    started_at = _now_iso()
    store.update_run(run_id, status="running", started_at=started_at, error=None)

    dataset_path = _resolve_dataset(str(run.get("dataset", "")))
    task_limit = int(run.get("task_limit") or 0)
    offline = bool(run.get("offline", True))

    saved_force_offline = os.environ.get("LLM_FORCE_OFFLINE")
    if offline:
        os.environ["LLM_FORCE_OFFLINE"] = "1"
    try:
        if predictor is None:
            predictor = make_predictor(str(run["system"]), offline=offline)

        try:
            from scripts.run_enterprise_eval import load_tasks

            tasks = load_tasks(dataset_path, task_limit or None)
        except Exception as exc:  # noqa: BLE001 - report as a failed run
            message = f"dataset could not be loaded: {type(exc).__name__}: {exc}"
            return store.update_run(
                run_id,
                status="failed",
                error=message[:2000],
                completed_at=_now_iso(),
            )

        total = len(tasks)
        store.update_run(run_id, total_tasks=total)
        if total == 0:
            return store.update_run(
                run_id,
                status="failed",
                error=f"dataset has no tasks: {dataset_path}",
                completed_at=_now_iso(),
            )

        step = _progress_every(total)
        records: list[dict[str, Any]] = []
        pending_cases: list[dict[str, Any]] = []
        failed = 0
        created_at = _now_iso()

        def _flush() -> None:
            nonlocal pending_cases
            if not pending_cases:
                return
            store.add_cases(run_id, pending_cases)
            pending_cases = []

        for index, task in enumerate(tasks, start=1):
            try:
                prediction = predictor(task)
            except Exception as exc:  # noqa: BLE001 - one task never aborts the run
                logger.warning(
                    "evaluation run %s task %s failed: %s",
                    run_id,
                    task.get("id"),
                    exc,
                )
                prediction = _failure_prediction(exc)
            scored = score_task(task, prediction)
            records.append(scored)
            if not scored.get("task_success"):
                failed += 1
            pending_cases.append(
                _case_from_score(
                    scored, case_index=index, created_at=created_at,
                )
            )

            if index % step == 0 or index == total:
                _flush()
                store.update_run(
                    run_id,
                    completed_tasks=index,
                    failed_tasks=failed,
                )

        summary = summarise(records)
        return store.update_run(
            run_id,
            status="completed",
            total_tasks=total,
            completed_tasks=len(records),
            failed_tasks=failed,
            summary=summary,
            completed_at=_now_iso(),
        )
    except Exception as exc:  # noqa: BLE001 - the run row records the failure
        logger.exception("evaluation run %s crashed", run_id)
        return store.update_run(
            run_id,
            status="failed",
            error=f"{type(exc).__name__}: {exc}"[:2000],
            completed_at=_now_iso(),
        )
    finally:
        if offline:
            if saved_force_offline is None:
                os.environ.pop("LLM_FORCE_OFFLINE", None)
            else:
                os.environ["LLM_FORCE_OFFLINE"] = saved_force_offline


def _worker(run_id: str) -> None:
    with _RUN_LOCK:
        try:
            execute_run(run_id)
        except KeyError:
            logger.warning("evaluation run %s disappeared before execution", run_id)
        except Exception:  # pragma: no cover - execute_run records its own errors
            logger.exception("evaluation worker for %s failed", run_id)


def submit_run(run_id: str) -> threading.Thread:
    """Start *run_id* on a daemon thread and return it (tests may join)."""
    thread = threading.Thread(
        target=_worker,
        args=(run_id,),
        name=f"eae-eval-{run_id[:8]}",
        daemon=True,
    )
    thread.start()
    return thread
