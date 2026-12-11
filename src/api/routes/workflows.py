"""API routes: resumable workflows (Phase 4.2).

Read-only discovery plus run lifecycle:

- start a run (``POST /api/workflows/{key}/runs``);
- inspect runs / their event log;
- resume a ``waiting_approval`` run after an approval;
- cancel / retry.

Permission mapping reuses the existing RBAC seed set: reading requires
``tasks:read``; cancel / retry require ``tasks:write``.  Department isolation
reuses :class:`DataScope`, the same rule as task history / approvals.

A high-risk skill step is never executed before approval: the runner pauses via
LangGraph ``interrupt()`` and only resumes when the queue row is approved.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.auth.dependencies import CurrentUser, require_permission
from src.auth.scope import DataScope
from src.core.config_loader import get_settings
from src.workflows.errors import (
    WorkflowConflictError,
    WorkflowDisabledError,
    WorkflowNotFoundError,
    WorkflowResumeError,
    WorkflowValidationError,
)
from src.workflows.models import TERMINAL_STATUSES, WorkflowDefinition
from src.workflows.runtime import get_workflow_runner

logger = logging.getLogger("eae.api.workflows")

router = APIRouter(tags=["workflows"])

__all__ = [
    "get_runner",
    "reset_runner",
    "router",
    "stream_run_events",
]


def get_runner():
    """Return the process-wide workflow runner (monkeypatched in tests)."""
    return get_workflow_runner()


def reset_runner() -> None:
    """Drop the cached runner (tests / configuration reload)."""
    from src.workflows.runtime import reset_workflow_runtime

    reset_workflow_runtime()


class WorkflowStepOut(BaseModel):
    id: str
    skill: str
    version: str | None = None
    description: str = ""
    inputs: dict[str, Any] = Field(default_factory=dict)
    when: Any = None
    on_error: str = "fail"


class WorkflowOut(BaseModel):
    key: str
    name: str
    version: int
    qualified_name: str
    description: str = ""
    steps: list[WorkflowStepOut] = Field(default_factory=list)


class WorkflowRunOut(BaseModel):
    id: str
    workflow_key: str
    workflow_name: str = ""
    definition_version: int = 1
    status: str
    current_step: str | None = None
    thread_id: str = ""
    idempotency_key: str | None = None
    retry_of: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    results: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    requested_by: str | None = None
    department_id: str | None = None
    created_at: str
    updated_at: str
    completed_at: str | None = None


class WorkflowEventOut(BaseModel):
    id: str
    run_id: str
    type: str
    step_id: str | None = None
    status: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    created_at: str


class WorkflowStartRequest(BaseModel):
    inputs: dict[str, Any] = Field(default_factory=dict)
    version: int | None = None
    idempotency_key: str | None = None


def _workflow_out(definition: WorkflowDefinition) -> WorkflowOut:
    return WorkflowOut(
        key=definition.key,
        name=definition.name,
        version=definition.version,
        qualified_name=definition.qualified_name,
        description=definition.description,
        steps=[WorkflowStepOut(**step.to_dict()) for step in definition.steps],
    )


def _run_out(run: dict[str, Any]) -> WorkflowRunOut:
    return WorkflowRunOut(**run)


def _event_out(event: dict[str, Any]) -> WorkflowEventOut:
    return WorkflowEventOut(**event)


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, WorkflowDisabledError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=exc.message,
        ) from exc
    if isinstance(exc, WorkflowNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=exc.message,
        ) from exc
    if isinstance(exc, WorkflowValidationError):
        raise HTTPException(
            status_code=422,
            detail={"message": exc.message, "errors": exc.details.get("errors", [])},
        ) from exc
    if isinstance(exc, (WorkflowConflictError, WorkflowResumeError)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=exc.message,
        ) from exc
    raise exc


def _require_enabled() -> None:
    if not get_settings().workflows.enabled:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="workflow center is disabled",
        )


def _require_visible(run: dict[str, Any], user: dict[str, Any] | None) -> None:
    if not DataScope.for_user(user).allows(run):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="workflow run belongs to another department",
        )


def _get_run_or_404(run_id: str) -> dict[str, Any]:
    run = get_runner().get_run(run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"workflow run {run_id!r} was not found",
        )
    return run


@router.get(
    "/workflows",
    response_model=list[WorkflowOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_workflows(user: CurrentUser = None) -> list[WorkflowOut]:
    """Latest version of every registered workflow definition."""
    if not get_settings().workflows.enabled:
        return []
    return [_workflow_out(d) for d in get_runner().list_definitions()]


@router.get(
    "/workflows/runs",
    response_model=list[WorkflowRunOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_runs(
    status_filter: str | None = Query(default=None, alias="status"),
    workflow_key: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = None,
) -> list[WorkflowRunOut]:
    """Run history, newest first, scoped by department."""
    if not get_settings().workflows.enabled:
        return []
    scope = DataScope.for_user(user)
    runs = get_runner().list_runs(
        limit=limit,
        offset=offset,
        status=status_filter,
        workflow_key=workflow_key,
        department_id=scope.department_id,
        department_scoped=scope.isolated,
    )
    return [_run_out(run) for run in runs]


@router.post(
    "/workflows/{key}/runs",
    response_model=WorkflowRunOut,
    dependencies=[Depends(require_permission("tasks:read"))],
)
async def start_run(
    key: str,
    body: WorkflowStartRequest,
    idempotency_header: str | None = Header(default=None, alias="Idempotency-Key"),
    user: CurrentUser = None,
) -> WorkflowRunOut:
    """Start one workflow run (idempotent on ``Idempotency-Key``)."""
    _require_enabled()
    runner = get_runner()
    try:
        definition = runner.registry.get(key, body.version)
    except WorkflowNotFoundError as exc:
        _raise_http(exc)
        raise AssertionError("unreachable") from exc
    idempotency_key = body.idempotency_key or idempotency_header
    try:
        run = await runner.start(
            definition,
            body.inputs,
            user=user,
            idempotency_key=idempotency_key,
        )
    except (WorkflowValidationError, WorkflowConflictError) as exc:
        _raise_http(exc)
        raise AssertionError("unreachable") from exc
    return _run_out(run)


@router.get(
    "/workflows/runs/{run_id}",
    response_model=WorkflowRunOut,
    dependencies=[Depends(require_permission("tasks:read"))],
)
def get_run(run_id: str, user: CurrentUser = None) -> WorkflowRunOut:
    run = _get_run_or_404(run_id)
    _require_visible(run, user)
    return _run_out(run)


@router.get(
    "/workflows/runs/{run_id}/events",
    response_model=list[WorkflowEventOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_events(
    run_id: str,
    limit: int = Query(default=500, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = None,
) -> list[WorkflowEventOut]:
    run = _get_run_or_404(run_id)
    _require_visible(run, user)
    return [
        _event_out(event)
        for event in get_runner().events(run_id, limit=limit, offset=offset)
    ]


def _sse(payload: dict[str, Any]) -> str:
    return (
        f"data: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"
    )


async def _stream_frames(
    run_id: str,
    runner: Any,
    *,
    poll_seconds: float,
    request: Request | None = None,
) -> AsyncIterator[str]:
    """Yield SSE frames until the run reaches a terminal status.

    Existing events are replayed first (``offset = already sent``), then new
    events are polled.  The event log is append-only, so the count is a stable
    cursor.  Synchronous store reads run in a thread to keep the event loop
    responsive for PostgreSQL-backed deployments.
    """
    cursor = 0
    last_status: str | None = None
    while True:
        if request is not None and await request.is_disconnected():
            return
        events = await asyncio.to_thread(runner.events, run_id, 200, cursor)
        for event in events:
            cursor += 1
            yield _sse({"type": "workflow_event", "event": event})
        run = await asyncio.to_thread(runner.get_run, run_id)
        if run is None:
            yield _sse({"type": "run_missing", "run_id": run_id})
            return
        current = run.get("status")
        if current != last_status:
            last_status = current
            yield _sse({"type": "run_status", "run": _run_out(run).model_dump()})
        if current in TERMINAL_STATUSES:
            yield _sse({
                "type": "run_finished",
                "run": _run_out(run).model_dump(),
            })
            return
        await asyncio.sleep(poll_seconds)


@router.get(
    "/workflows/runs/{run_id}/events/stream",
    dependencies=[Depends(require_permission("tasks:read"))],
)
async def stream_run_events(
    run_id: str,
    request: Request,
    poll_seconds: float = Query(default=1.0, ge=0.1, le=10.0),
    user: CurrentUser = None,
) -> StreamingResponse:
    """Server-Sent Events stream of one run's event log (Phase 4.3)."""
    _require_enabled()
    run = _get_run_or_404(run_id)
    _require_visible(run, user)
    return StreamingResponse(
        _stream_frames(
            run_id, get_runner(), poll_seconds=poll_seconds, request=request,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post(
    "/workflows/runs/{run_id}/resume",
    response_model=WorkflowRunOut,
    dependencies=[Depends(require_permission("tasks:read"))],
)
async def resume_run(run_id: str, user: CurrentUser = None) -> WorkflowRunOut:
    """Resume a run paused on an approval (re-checks the queue)."""
    _require_enabled()
    run = _get_run_or_404(run_id)
    _require_visible(run, user)
    try:
        updated = await get_runner().resume(run_id, user=user)
    except (
        WorkflowConflictError,
        WorkflowNotFoundError,
        WorkflowResumeError,
    ) as exc:
        _raise_http(exc)
        raise AssertionError("unreachable") from exc
    return _run_out(updated)


@router.post(
    "/workflows/runs/{run_id}/cancel",
    response_model=WorkflowRunOut,
    dependencies=[Depends(require_permission("tasks:write"))],
)
def cancel_run(run_id: str, user: CurrentUser = None) -> WorkflowRunOut:
    _require_enabled()
    run = _get_run_or_404(run_id)
    _require_visible(run, user)
    try:
        updated = get_runner().cancel(run_id)
    except (WorkflowConflictError, WorkflowNotFoundError) as exc:
        _raise_http(exc)
        raise AssertionError("unreachable") from exc
    return _run_out(updated)


@router.post(
    "/workflows/runs/{run_id}/retry",
    response_model=WorkflowRunOut,
    dependencies=[Depends(require_permission("tasks:write"))],
)
async def retry_run(run_id: str, user: CurrentUser = None) -> WorkflowRunOut:
    _require_enabled()
    run = _get_run_or_404(run_id)
    _require_visible(run, user)
    try:
        updated = await get_runner().retry(run_id, user=user)
    except (
        WorkflowConflictError,
        WorkflowNotFoundError,
        WorkflowValidationError,
    ) as exc:
        _raise_http(exc)
        raise AssertionError("unreachable") from exc
    return _run_out(updated)
