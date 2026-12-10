"""API routes: human-in-the-loop approval queue (Phase 4.1).

Listing is read-only and governed by ``tasks:read``; approving or rejecting is
an operator action governed by ``tasks:write``.  Decisions are scoped to the
caller's department (same rule as task history) and enforce the four-eyes
principle: the requester cannot decide their own approval.

A decision does **not** execute anything by itself.  It only flips the queue
row; a resumed run of the same ``run_id`` is what lets the queue-backed gate
execute the high-risk step.  That keeps "approval" and "execution" as two
separate, auditable events.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from src.auth.dependencies import CurrentUser, require_permission
from src.auth.scope import DataScope
from src.skills.approval_queue import (
    ApprovalConflictError,
    ApprovalExpiredError,
    ApprovalNotFoundError,
    ApprovalQueue,
    get_approval_queue,
)

logger = logging.getLogger("eae.api.approvals")

router = APIRouter(tags=["approvals"])

__all__ = ["get_queue", "reset_queue", "router"]


def get_queue() -> ApprovalQueue:
    """Return the process-wide approval queue (monkeypatched in tests)."""
    return get_approval_queue()


def reset_queue() -> None:
    """Drop the cached queue (tests / configuration reload)."""
    from src.skills.approval_queue import reset_approval_queue

    reset_approval_queue()


class ApprovalOut(BaseModel):
    id: str
    run_id: str
    skill: str
    version: str = ""
    step_id: str
    capability: str
    risk_level: str = "high"
    status: str
    requested_by: str | None = None
    department_id: str | None = None
    reason: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    decided_by: str | None = None
    decided_at: str | None = None
    comment: str = ""
    expires_at: str | None = None
    created_at: str
    expired: bool = False


class ApprovalDecisionBody(BaseModel):
    comment: str = ""


class ApprovalExpireOut(BaseModel):
    expired: int


def _to_out(record: dict[str, Any]) -> ApprovalOut:
    return ApprovalOut(
        id=record["id"],
        run_id=record["run_id"],
        skill=record["skill"],
        version=record.get("version", ""),
        step_id=record["step_id"],
        capability=record["capability"],
        risk_level=record.get("risk_level", "high"),
        status=record["status"],
        requested_by=record.get("requested_by"),
        department_id=record.get("department_id"),
        reason=record.get("reason", ""),
        payload=record.get("payload") or {},
        decided_by=record.get("decided_by"),
        decided_at=record.get("decided_at"),
        comment=record.get("comment", ""),
        expires_at=record.get("expires_at"),
        created_at=record["created_at"],
        expired=record["status"] == "expired",
    )


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, ApprovalNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=exc.message,
        ) from exc
    if isinstance(exc, (ApprovalExpiredError, ApprovalConflictError)):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=exc.message,
        ) from exc
    raise exc


def _decided_by(user: dict[str, Any] | None) -> str:
    username = (user or {}).get("username")
    return str(username) if username else "anonymous"


@router.get(
    "/approvals",
    response_model=list[ApprovalOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_approvals(
    status_filter: str | None = Query(default=None, alias="status"),
    run_id: str | None = Query(default=None),
    skill: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = None,
) -> list[ApprovalOut]:
    """Pending / decided approvals, newest first, scoped by department."""
    scope = DataScope.for_user(user)
    queue = get_queue()
    records = queue.list(
        limit=limit,
        offset=offset,
        status=status_filter,
        run_id=run_id,
        skill=skill,
        department_id=scope.department_id,
        department_scoped=scope.isolated,
    )
    return [_to_out(record) for record in records]


@router.post(
    "/approvals/expire",
    response_model=ApprovalExpireOut,
    dependencies=[Depends(require_permission("tasks:write"))],
)
def expire_approvals(user: CurrentUser = None) -> ApprovalExpireOut:
    """Sweep pending approvals whose expiry has passed."""
    return ApprovalExpireOut(expired=get_queue().expire_due())


@router.get(
    "/approvals/{approval_id}",
    response_model=ApprovalOut,
    dependencies=[Depends(require_permission("tasks:read"))],
)
def get_approval(
    approval_id: str,
    user: CurrentUser = None,
) -> ApprovalOut:
    queue = get_queue()
    try:
        record = queue.get(approval_id)
    except ApprovalNotFoundError as exc:
        _raise_http(exc)
        raise AssertionError("unreachable") from exc
    scope = DataScope.for_user(user)
    if not scope.allows(record):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="approval belongs to another department",
        )
    return _to_out(record)


@router.post(
    "/approvals/{approval_id}/approve",
    response_model=ApprovalOut,
    dependencies=[Depends(require_permission("tasks:write"))],
)
def approve_approval(
    approval_id: str,
    body: ApprovalDecisionBody | None = None,
    user: CurrentUser = None,
) -> ApprovalOut:
    """Approve one pending request (four-eyes enforced)."""
    return _decide(approval_id, "approved", body, user)


@router.post(
    "/approvals/{approval_id}/reject",
    response_model=ApprovalOut,
    dependencies=[Depends(require_permission("tasks:write"))],
)
def reject_approval(
    approval_id: str,
    body: ApprovalDecisionBody | None = None,
    user: CurrentUser = None,
) -> ApprovalOut:
    """Reject one pending request (four-eyes enforced)."""
    return _decide(approval_id, "rejected", body, user)


def _decide(
    approval_id: str,
    decision: str,
    body: ApprovalDecisionBody | None,
    user: dict[str, Any] | None,
) -> ApprovalOut:
    queue = get_queue()
    try:
        record = queue.get(approval_id)
        scope = DataScope.for_user(user)
        if not scope.allows(record):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="approval belongs to another department",
            )
        updated = queue.decide(
            approval_id,
            status=decision,
            decided_by=_decided_by(user),
            comment=(body.comment if body is not None else ""),
        )
    except (ApprovalNotFoundError, ApprovalExpiredError, ApprovalConflictError) as exc:
        _raise_http(exc)
        raise AssertionError("unreachable") from exc
    return _to_out(updated)
