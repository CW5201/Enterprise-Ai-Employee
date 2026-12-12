"""API routes: Agent Trace and cost aggregation (Phase 5.2).

Read-only endpoints over the trace records written by the model usage sink,
the tool-call hook and the task runner:

- ``GET /api/trace/tasks/{request_id}``  full chronological trace for one task;
- ``GET /api/trace/model-calls``         model-call ledger;
- ``GET /api/trace/tool-invocations``    tool-call ledger;
- ``GET /api/trace/events``              task / node lifecycle events;
- ``GET /api/trace/costs``               token + cost aggregation.

All endpoints reuse the existing ``tasks:read`` permission and the same
department ``DataScope`` as every other business read.  When tracing is disabled
(``TRACE_ENABLED=false``) they return empty data instead of failing, so the
feature stays purely additive.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from src.auth.dependencies import CurrentUser, require_permission
from src.auth.scope import DataScope
from src.trace.runtime import get_trace_service

__all__ = ["router"]

router = APIRouter(tags=["trace"])


class ModelCallOut(BaseModel):
    id: str
    request_id: str = ""
    task: str | None = None
    node: str | None = None
    model: str = ""
    provider: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: float | None = None
    attempts: int = 1
    fallback_from: str | None = None
    offline: bool = False
    estimated_tokens: bool = False
    created_at: str = ""


class ToolInvocationOut(BaseModel):
    id: str
    request_id: str = ""
    task: str | None = None
    tool: str = ""
    ok: bool = False
    error: str | None = None
    duration_ms: float | None = None
    audit_id: str | None = None
    evidence_ref: str | None = None
    created_at: str = ""


class TaskEventOut(BaseModel):
    id: str
    request_id: str = ""
    task: str | None = None
    type: str = ""
    node: str | None = None
    status: str | None = None
    data: dict[str, Any] = {}
    created_at: str = ""


class CostSummaryOut(BaseModel):
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    by_model: dict[str, dict[str, Any]] = Field(default_factory=dict)


class TaskTraceOut(BaseModel):
    request_id: str
    enabled: bool = True
    events: list[TaskEventOut] = []
    model_calls: list[ModelCallOut] = []
    tool_invocations: list[ToolInvocationOut] = []
    costs: CostSummaryOut = Field(default_factory=CostSummaryOut)


def _scope_filters(scope: DataScope) -> dict[str, Any]:
    return {
        "department_id": scope.department_id,
        "department_scoped": scope.isolated,
    }


@router.get(
    "/trace/tasks/{request_id}",
    response_model=TaskTraceOut,
    dependencies=[Depends(require_permission("tasks:read"))],
)
def get_task_trace(
    request_id: str,
    limit: int = Query(default=500, ge=1, le=2000),
    user: CurrentUser = None,
) -> TaskTraceOut:
    """Return one task's events, model calls, tools and cost summary."""
    service = get_trace_service()
    scope = DataScope.for_user(user)
    trace = service.task_trace(
        request_id,
        limit=limit,
        department_id=scope.department_id,
        department_scoped=scope.isolated,
    )
    return TaskTraceOut(**trace)


@router.get(
    "/trace/model-calls",
    response_model=list[ModelCallOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_model_calls(
    response: Response,
    request_id: str | None = Query(default=None),
    task: str | None = Query(default=None),
    model: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = None,
) -> list[ModelCallOut]:
    """List model calls, newest first, scoped to the caller's department."""
    service = get_trace_service()
    scope = DataScope.for_user(user)
    filters: dict[str, Any] = {
        "request_id": request_id,
        "task": task,
        "model": model,
        **_scope_filters(scope),
    }
    total = service.count_model_calls(**filters)
    rows = service.list_model_calls(**filters, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    return [ModelCallOut(**row) for row in rows]


@router.get(
    "/trace/tool-invocations",
    response_model=list[ToolInvocationOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_tool_invocations(
    response: Response,
    request_id: str | None = Query(default=None),
    task: str | None = Query(default=None),
    tool: str | None = Query(default=None),
    ok: bool | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = None,
) -> list[ToolInvocationOut]:
    """List tool invocations, newest first, scoped to the caller."""
    service = get_trace_service()
    scope = DataScope.for_user(user)
    filters: dict[str, Any] = {
        "request_id": request_id,
        "task": task,
        "tool": tool,
        "ok": ok,
        **_scope_filters(scope),
    }
    total = service.count_tool_invocations(**filters)
    rows = service.list_tool_invocations(**filters, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    return [ToolInvocationOut(**row) for row in rows]


@router.get(
    "/trace/events",
    response_model=list[TaskEventOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_task_events(
    response: Response,
    request_id: str | None = Query(default=None),
    task: str | None = Query(default=None),
    type: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = None,
) -> list[TaskEventOut]:
    """List task / node events, newest first, scoped to the caller."""
    service = get_trace_service()
    scope = DataScope.for_user(user)
    filters: dict[str, Any] = {
        "request_id": request_id,
        "task": task,
        "type": type,
        **_scope_filters(scope),
    }
    total = service.count_task_events(**filters)
    rows = service.list_task_events(**filters, limit=limit, offset=offset)
    response.headers["X-Total-Count"] = str(total)
    return [TaskEventOut(**row) for row in rows]


@router.get(
    "/trace/costs",
    response_model=CostSummaryOut,
    dependencies=[Depends(require_permission("tasks:read"))],
)
def get_cost_summary(
    request_id: str | None = Query(default=None),
    task: str | None = Query(default=None),
    user: CurrentUser = None,
) -> CostSummaryOut:
    """Aggregate token / cost totals, optionally for one task or request."""
    service = get_trace_service()
    scope = DataScope.for_user(user)
    summary = service.cost_summary(
        request_id=request_id,
        task=task,
        **_scope_filters(scope),
    )
    return CostSummaryOut(**summary)
