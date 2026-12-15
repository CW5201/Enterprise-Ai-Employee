"""API route: evaluation - artifacts + task-ified Evaluation Center runs.

Phase 6.6 (pre-6.5): expose the baseline / ablation summary JSON so the Vue3
evaluation dashboard can render real numbers.  No hardcoding in the frontend;
all data comes from the artifact files.

Phase 6.5: add task-ified runs on top of the Phase 5 harness.  A run is created
with ``POST /api/evaluation/runs``, executes in a background thread and reports
real progress, the aggregate summary and per-task failure cases.  The existing
``GET /api/evaluation/summary`` contract is unchanged.

Routes:
- GET  /api/evaluation/summary          Phase 5 artifacts (unchanged)
- GET  /api/evaluation/systems          runnable Phase 5 systems
- POST /api/evaluation/runs             create + queue a run
- GET  /api/evaluation/runs             run history (newest first)
- GET  /api/evaluation/runs/{id}        one run + its failure cases
- GET  /api/evaluation/runs/{id}/cases  paged per-task results
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from src.api.redaction import to_plain
from src.auth.dependencies import CurrentUser, require_permission
from src.auth.scope import DataScope, department_for_write
from src.core.config_loader import get_settings
from src.core.pii_redaction import redact_value
from src.evaluation import run_executor

router = APIRouter(tags=["evaluation"])
logger = logging.getLogger("eae.api.evaluation")

# Project root = 3 levels up from this file: routes -> api -> src -> root
_ROOT = Path(__file__).resolve().parents[3]
_PHASE5 = _ROOT / "artifacts" / "phase5" / "baseline_ablation_summary.json"
_PHASE_REPORT = _ROOT / "docs" / "phase5" / "EXPERIMENT_REPORT.md"
_PHASE4 = _ROOT / "artifacts" / "phase4" / "verification_summary.json"


# ---------------------------------------------------------------------------
# Phase 5 artifact summary (unchanged contract)
# ---------------------------------------------------------------------------


def _load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        logger.exception("failed to load %s", path)
        return None


def _md_summary(text: str, max_chars: int = 6000) -> str:
    """First N chars of the report, capped so the API stays cheap."""
    return text[:max_chars]


@router.get("/evaluation/summary")
def evaluation_summary() -> dict[str, Any]:
    """Return the Phase 5 baseline/ablation + Phase 4 verification data."""
    result: dict[str, Any] = {
        "baselines": {},
        "ablations": {},
        "verification": {},
        "available": False,
        "report_path": str(_PHASE_REPORT.relative_to(_ROOT)) if _PHASE_REPORT.is_file() else None,
        "report_excerpt": None,
    }

    p5 = _load_json(_PHASE5)
    if p5:
        systems: dict[str, Any] = p5.get("systems", {})
        for name, data in systems.items():
            summary = data.get("summary", {}).get("overall", {})
            config = data.get("config", {})
            kind = config.get("kind", "system")
            if kind == "ablation":
                result["ablations"][name] = {"metrics": summary, "config": config}
            else:
                # kind "system" (full) and "baseline" both belong to the
                # baseline group from the dashboard's perspective.
                result["baselines"][name] = {"metrics": summary, "config": config}
        result["available"] = True

    p4 = _load_json(_PHASE4)
    if p4:
        result["verification"] = p4

    if _PHASE_REPORT.is_file():
        try:
            result["report_excerpt"] = _md_summary(_PHASE_REPORT.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            logger.exception("failed to read experiment report")

    return result


# ---------------------------------------------------------------------------
# Phase 6.5: task-ified runs
# ---------------------------------------------------------------------------


class EvaluationRunCreate(BaseModel):
    """Create one run.  The dataset path is server-side only."""

    system: str | None = None
    limit: int | None = None
    offline: bool | None = None


class EvaluationCaseOut(BaseModel):
    id: str
    case_index: int
    task_id: str
    task_type: str | None = None
    difficulty: str | None = None
    success: bool
    route_correct: bool
    tool_f1: float | None = None
    answer_exact: bool
    any_error: bool
    latency_ms: float | None = None
    failure_categories: list[Any] = []
    expected: dict[str, Any] = {}
    predicted: dict[str, Any] = {}
    errors: list[Any] = []
    created_at: str


class EvaluationRunOut(BaseModel):
    id: str
    system: str
    kind: str = "system"
    dataset: str
    status: str
    offline: bool
    task_limit: int = 0
    total_tasks: int = 0
    completed_tasks: int = 0
    failed_tasks: int = 0
    progress: float = 0.0
    summary: dict[str, Any] = {}
    error: str | None = None
    requested_by: str | None = None
    created_at: str
    started_at: str | None = None
    completed_at: str | None = None


class EvaluationRunDetail(EvaluationRunOut):
    failure_count: int = 0
    failures: list[EvaluationCaseOut] = []


class EvaluationRunList(BaseModel):
    items: list[EvaluationRunOut]
    total: int


class EvaluationCaseList(BaseModel):
    items: list[EvaluationCaseOut]
    total: int
    failed_only: bool = False


class EvaluationSystemOut(BaseModel):
    name: str
    kind: str
    description: str


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _run_store():
    from src.evaluation.run_store import get_run_store

    return get_run_store()


def _to_run_out(record: dict[str, Any]) -> EvaluationRunOut:
    total = int(record.get("total_tasks") or 0)
    completed = int(record.get("completed_tasks") or 0)
    summary = record.get("summary") or {}
    if not isinstance(summary, dict):
        summary = {}
    return EvaluationRunOut(
        id=str(record["id"]),
        system=str(record.get("system", "")),
        kind=str(record.get("kind", "system")),
        dataset=str(record.get("dataset", "")),
        status=str(record.get("status", "queued")),
        offline=bool(record.get("offline", True)),
        task_limit=int(record.get("task_limit") or 0),
        total_tasks=total,
        completed_tasks=completed,
        failed_tasks=int(record.get("failed_tasks") or 0),
        progress=round(completed / total, 4) if total else 0.0,
        summary=summary,
        error=record.get("error"),
        requested_by=record.get("requested_by"),
        created_at=str(record.get("created_at", "")),
        started_at=record.get("started_at"),
        completed_at=record.get("completed_at"),
    )


def _to_case_out(record: dict[str, Any]) -> EvaluationCaseOut:
    return EvaluationCaseOut(
        id=str(record["id"]),
        case_index=int(record.get("case_index") or 0),
        task_id=str(record.get("task_id", "")),
        task_type=record.get("task_type"),
        difficulty=record.get("difficulty"),
        success=bool(record.get("success", False)),
        route_correct=bool(record.get("route_correct", False)),
        tool_f1=record.get("tool_f1"),
        answer_exact=bool(record.get("answer_exact", False)),
        any_error=bool(record.get("any_error", False)),
        latency_ms=record.get("latency_ms"),
        failure_categories=list(record.get("failure_categories") or []),
        expected=redact_value(to_plain(record.get("expected") or {})),
        predicted=redact_value(to_plain(record.get("predicted") or {})),
        errors=list(record.get("errors") or []),
        created_at=str(record.get("created_at", "")),
    )


def _scope(user: CurrentUser) -> DataScope:
    return DataScope.for_user(user)


def _visible(record: dict[str, Any], user: CurrentUser) -> bool:
    return _scope(user).allows(record)


@router.get(
    "/evaluation/systems",
    response_model=list[EvaluationSystemOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_evaluation_systems() -> list[EvaluationSystemOut]:
    """List the Phase 5 systems a run can execute."""
    from src.evaluation.enterprise_systems import all_systems

    return [
        EvaluationSystemOut(
            name=system.name,
            kind=system.kind,
            description=system.description,
        )
        for system in all_systems()
    ]


@router.post(
    "/evaluation/runs",
    response_model=EvaluationRunOut,
    status_code=201,
    dependencies=[Depends(require_permission("tasks:write"))],
)
def create_evaluation_run(
    body: EvaluationRunCreate, user: CurrentUser = None,
) -> EvaluationRunOut:
    """Queue one evaluation run and return it immediately (status ``queued``)."""
    from src.evaluation.enterprise_systems import get_system

    settings = get_settings().evaluation
    system_name = (body.system or settings.run_default_system).strip()
    try:
        config = get_system(system_name)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    requested_limit = (
        body.limit if body.limit is not None else settings.run_default_limit
    )
    task_limit = max(1, min(int(requested_limit), settings.run_max_limit))
    offline = settings.run_offline if body.offline is None else bool(body.offline)

    dataset = Path(settings.run_dataset_path)
    resolved = dataset if dataset.is_absolute() else _ROOT / dataset
    if not resolved.is_file():
        raise HTTPException(
            status_code=400,
            detail=f"evaluation dataset not found: {settings.run_dataset_path}",
        )

    record: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "department_id": department_for_write(user),
        "system": system_name,
        "kind": config.kind,
        "dataset": settings.run_dataset_path,
        "status": "queued",
        "offline": offline,
        "task_limit": task_limit,
        "total_tasks": 0,
        "completed_tasks": 0,
        "failed_tasks": 0,
        "summary": {},
        "error": None,
        "requested_by": (user or {}).get("username"),
        "created_at": _now_iso(),
        "started_at": None,
        "completed_at": None,
    }

    store = _run_store()
    stored = store.create_run(record)
    try:
        store.prune(settings.run_keep)
    except Exception:  # noqa: BLE001 - pruning must never block a new run
        logger.warning("evaluation run prune failed", exc_info=True)

    run_executor.submit_run(str(record["id"]))
    return _to_run_out(stored)


@router.get(
    "/evaluation/runs",
    response_model=EvaluationRunList,
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_evaluation_runs(
    response: Response,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status: str | None = None,
    user: CurrentUser = None,
) -> EvaluationRunList:
    """Run history, newest first, narrowed to the caller's department."""
    scope = _scope(user)
    store = _run_store()
    total = store.count_runs(
        status=status,
        department_id=scope.department_id,
        department_scoped=scope.isolated,
    )
    records = store.list_runs(
        limit,
        offset,
        status=status,
        department_id=scope.department_id,
        department_scoped=scope.isolated,
    )
    response.headers["X-Total-Count"] = str(total)
    return EvaluationRunList(
        items=[_to_run_out(record) for record in records],
        total=total,
    )


@router.get(
    "/evaluation/runs/{run_id}/cases",
    response_model=EvaluationCaseList,
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_evaluation_cases(
    run_id: str,
    response: Response,
    failed_only: bool = False,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: CurrentUser = None,
) -> EvaluationCaseList:
    """Paged per-task results; ``failed_only=true`` lists failure cases."""
    store = _run_store()
    run = store.get_run(run_id)
    if run is None or not _visible(run, user):
        raise HTTPException(status_code=404, detail="evaluation run not found")

    total = store.count_cases(run_id, failed_only=failed_only)
    cases = store.list_cases(
        run_id, limit, offset, failed_only=failed_only,
    )
    response.headers["X-Total-Count"] = str(total)
    return EvaluationCaseList(
        items=[_to_case_out(case) for case in cases],
        total=total,
        failed_only=failed_only,
    )


@router.get(
    "/evaluation/runs/{run_id}",
    response_model=EvaluationRunDetail,
    dependencies=[Depends(require_permission("tasks:read"))],
)
def get_evaluation_run(
    run_id: str, user: CurrentUser = None,
) -> EvaluationRunDetail:
    """One run plus its 20 newest failure cases."""
    store = _run_store()
    record = store.get_run(run_id)
    if record is None or not _visible(record, user):
        raise HTTPException(status_code=404, detail="evaluation run not found")

    base = _to_run_out(record)
    failures = store.list_cases(run_id, limit=20, failed_only=True)
    return EvaluationRunDetail(
        **base.model_dump(),
        failure_count=store.count_cases(run_id, failed_only=True),
        failures=[_to_case_out(case) for case in failures],
    )


__all__ = ["router"]
