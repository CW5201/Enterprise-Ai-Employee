"""API routes: Enterprise Skill Center (Phase 3.3).

Read-only discovery plus one governed execution endpoint and a run audit view.
The center is disabled by default: list endpoints return empty arrays, detail
returns ``404`` and ``POST /api/skills/{name}/run`` returns ``503`` until a
deployment sets ``SKILLS_ENABLED=true``.

Permission mapping reuses the existing RBAC seed set:

- listing / detail require ``tasks:read``;
- running a skill requires ``tasks:read`` at the route boundary, while the
  per-skill ``permissions`` declared on the definition are enforced inside
  :class:`SkillEngine` (e.g. ``meeting_management`` needs ``tasks:write``);
- the run audit log requires ``audit:read``.

High-risk steps are **not** auto-approved.  The runtime engine keeps the
``BlockingApprovalGate``, so such a run returns ``status=approval_required``
with the blocked step and no side effect.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from src.auth.dependencies import CurrentUser, require_permission
from src.skills.engine import SkillEngine
from src.skills.errors import (
    SkillDependencyError,
    SkillDisabledError,
    SkillNotFoundError,
    SkillPermissionError,
    SkillValidationError,
)
from src.skills.models import SkillDefinition, SkillRunResult
from src.skills.runtime import get_skill_engine

logger = logging.getLogger("eae.api.skills")

router = APIRouter(tags=["skills"])

__all__ = ["get_engine", "reset_engine", "router"]


def get_engine() -> SkillEngine:
    """Return the process-wide engine (delegates to the runtime cache)."""
    return get_skill_engine()


def reset_engine() -> None:
    """Drop the cached engine (tests / configuration reload)."""
    from src.skills.runtime import reset_skill_engine

    reset_skill_engine()


class SkillStepOut(BaseModel):
    id: str
    capability: str
    description: str = ""
    risk_level: str = "low"
    requires_approval: bool = False
    required: bool = True
    on_missing: str = "fail"
    on_error: str = "fail"


class SkillOut(BaseModel):
    name: str
    version: str
    qualified_name: str
    description: str = ""
    status: str
    risk_level: str = "low"
    effective_risk: str = "low"
    requires_approval: bool = False
    permissions: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    created_at: float = 0.0
    published_at: float = 0.0
    steps: list[SkillStepOut] = Field(default_factory=list)


class SkillRunRequest(BaseModel):
    inputs: dict[str, Any] = Field(default_factory=dict)
    version: str | None = None


class SkillStepResultOut(BaseModel):
    step_id: str
    capability: str
    status: str
    ok: bool = False
    risk_level: str = "low"
    data: Any = None
    error: str | None = None
    duration_ms: float = 0.0
    approval: dict[str, Any] | None = None


class SkillRunOut(BaseModel):
    run_id: str
    skill: str
    version: str
    qualified_name: str
    status: str
    ok: bool
    steps: list[SkillStepResultOut] = Field(default_factory=list)
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    duration_ms: float = 0.0
    approval_required: bool = False


class SkillAuditOut(BaseModel):
    ts: float
    run_id: str
    skill: str
    version: str
    step_id: str | None = None
    capability: str | None = None
    status: str
    ok: bool = False
    risk_level: str | None = None
    approval_required: bool = False
    duration_ms: float = 0.0
    error: str | None = None
    user: str | None = None
    input: Any = None


def _skill_out(skill: SkillDefinition) -> SkillOut:
    return SkillOut(
        name=skill.name,
        version=skill.version,
        qualified_name=skill.qualified_name,
        description=skill.description,
        status=skill.status,
        risk_level=skill.risk_level,
        effective_risk=skill.effective_risk,
        requires_approval=skill.requires_approval,
        permissions=list(skill.permissions),
        tags=list(skill.tags),
        input_schema=skill.input_schema,
        output_schema=skill.output_schema,
        created_at=skill.created_at,
        published_at=skill.published_at,
        steps=[
            SkillStepOut(
                id=step.id,
                capability=step.capability,
                description=step.description,
                risk_level=step.risk_level,
                requires_approval=step.requires_approval,
                required=step.required,
                on_missing=step.on_missing,
                on_error=step.on_error,
            )
            for step in skill.steps
        ],
    )


def _run_out(result: SkillRunResult) -> SkillRunOut:
    return SkillRunOut(
        run_id=result.run_id,
        skill=result.skill,
        version=result.version,
        qualified_name=result.qualified_name,
        status=result.status,
        ok=result.ok,
        steps=[
            SkillStepResultOut(
                step_id=step.step_id,
                capability=step.capability,
                status=step.status,
                ok=step.ok,
                risk_level=step.risk_level,
                data=step.data,
                error=step.error,
                duration_ms=step.duration_ms,
                approval=step.approval,
            )
            for step in result.steps
        ],
        output=result.output,
        error=result.error,
        duration_ms=result.duration_ms,
        approval_required=result.approval_required,
    )


def _raise_http(exc: Exception) -> None:
    """Map skill errors to HTTP status codes (never leak a traceback)."""
    if isinstance(exc, SkillDisabledError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=exc.message,
        ) from exc
    if isinstance(exc, SkillNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=exc.message,
        ) from exc
    if isinstance(exc, SkillPermissionError):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=exc.message,
        ) from exc
    if isinstance(exc, SkillValidationError):
        raise HTTPException(
            status_code=422,
            detail={"message": exc.message, "errors": exc.details.get("errors", [])},
        ) from exc
    if isinstance(exc, SkillDependencyError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=exc.message,
        ) from exc
    raise exc


@router.get(
    "/skills",
    response_model=list[SkillOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_skills(
    include_unpublished: bool = Query(default=False),
    user: CurrentUser = None,
) -> list[SkillOut]:
    """Latest runnable version of every registered skill."""
    engine = get_engine()
    return [
        _skill_out(skill)
        for skill in engine.list_skills(include_unpublished=include_unpublished)
    ]


@router.get(
    "/skills/audit",
    response_model=list[SkillAuditOut],
    dependencies=[Depends(require_permission("audit:read"))],
)
def list_skill_audit(
    limit: int = Query(default=100, ge=1, le=1000),
    user: CurrentUser = None,
) -> list[SkillAuditOut]:
    """Recent skill step / run audit records (newest first, redacted)."""
    engine = get_engine()
    records = list(reversed(engine.audit_log))[:limit]
    return [SkillAuditOut(**record) for record in records]


@router.get(
    "/skills/{name}",
    response_model=SkillOut,
    dependencies=[Depends(require_permission("tasks:read"))],
)
def get_skill(
    name: str,
    version: str | None = Query(default=None),
    include_unpublished: bool = Query(default=False),
    user: CurrentUser = None,
) -> SkillOut:
    """One skill definition (latest published version unless ``version``)."""
    engine = get_engine()
    try:
        skill = engine.get_skill(
            name, version, include_unpublished=include_unpublished,
        )
    except (SkillDisabledError, SkillNotFoundError) as exc:
        _raise_http(exc)
        raise AssertionError("unreachable") from exc
    return _skill_out(skill)


@router.post(
    "/skills/{name}/run",
    response_model=SkillRunOut,
    dependencies=[Depends(require_permission("tasks:read"))],
)
def run_skill(
    name: str,
    body: SkillRunRequest,
    user: CurrentUser = None,
) -> SkillRunOut:
    """Run one skill; high-risk steps return ``approval_required``."""
    engine = get_engine()
    try:
        result = engine.run(
            name, body.inputs, user=user, version=body.version,
        )
    except (
        SkillDependencyError,
        SkillDisabledError,
        SkillNotFoundError,
        SkillPermissionError,
        SkillValidationError,
    ) as exc:
        _raise_http(exc)
        raise AssertionError("unreachable") from exc
    return _run_out(result)
