"""Persistent approval queue + queue-backed approval gate (Phase 4.1).

Phase 3 always *blocked* high-risk steps with :class:`BlockingApprovalGate`.
Phase 4 turns that block into a durable, decidable queue:

1. the first time a high-risk step is reached, a ``pending`` approval row is
   written and the step is still **not** executed;
2. an approver (never the requester when ``four_eyes`` is on) marks the row
   ``approved`` or ``rejected`` through ``/api/approvals``;
3. re-running the same ``run_id`` lets the gate see the ``approved`` row and
   execute exactly that step — nothing else is auto-approved.

The queue is storage-agnostic: PostgreSQL for durable deployments, an
in-memory repository for the default deployment and tests.  Approval records
carry a redacted payload so reviewers see what would happen without seeing
secrets.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from src.core.config_loader import SkillSettings, get_settings
from src.core.exceptions import AppError
from src.db.repositories.approval_repository import (
    ApprovalRepository,
    InMemoryApprovalRepository,
    PostgresApprovalRepository,
)
from src.skills.approval import ApprovalDecision, ApprovalRequest
from src.skills.models import SkillDefinition, SkillStep

logger = logging.getLogger("eae.skills.approval_queue")

__all__ = [
    "ApprovalConflictError",
    "ApprovalError",
    "ApprovalExpiredError",
    "ApprovalNotFoundError",
    "ApprovalQueue",
    "QueueApprovalGate",
    "build_approval_repository",
    "get_approval_queue",
    "reset_approval_queue",
]

_SENSITIVE_KEYS = ("password", "secret", "token", "api_key", "apikey", "authorization")


class ApprovalError(AppError):
    """Base class for approval queue failures."""

    code = "approval_error"


class ApprovalNotFoundError(ApprovalError):
    """No approval matches the requested id."""

    code = "approval_not_found"


class ApprovalConflictError(ApprovalError):
    """The approval is already decided or violates the four-eyes rule."""

    code = "approval_conflict"


class ApprovalExpiredError(ApprovalConflictError):
    """The approval expired before it was decided."""

    code = "approval_expired"


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: ("***" if _is_sensitive(key) else _redact(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _is_sensitive(key: str) -> bool:
    lowered = str(key).lower()
    return any(marker in lowered for marker in _SENSITIVE_KEYS)


class ApprovalQueue:
    """Human-in-the-loop approval queue over an :class:`ApprovalRepository`."""

    def __init__(
        self,
        repository: ApprovalRepository,
        *,
        four_eyes: bool = True,
        expiry_seconds: int = 86400,
        clock: Callable[[], float] = time.time,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._repository = repository
        self._four_eyes = bool(four_eyes)
        self._expiry_seconds = max(0, int(expiry_seconds))
        self._clock = clock
        self._id_factory = id_factory or (lambda: uuid.uuid4().hex)

    @property
    def repository(self) -> ApprovalRepository:
        return self._repository

    @property
    def four_eyes(self) -> bool:
        return self._four_eyes

    @property
    def expiry_seconds(self) -> int:
        return self._expiry_seconds

    # -- queue operations ---------------------------------------------------

    def lookup(self, run_id: str, step_id: str) -> dict[str, Any] | None:
        return self._repository.find_run_step(run_id, step_id)

    def request(
        self,
        *,
        run_id: str,
        skill: SkillDefinition,
        step: SkillStep,
        inputs: dict[str, Any],
        user: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Queue one high-risk step (idempotent per ``run_id`` / ``step_id``)."""
        existing = self._repository.find_run_step(run_id, step.id)
        if existing is not None:
            return existing
        now = self._clock()
        user = user or {}
        expires_at = (
            _iso(now + self._expiry_seconds)
            if self._expiry_seconds > 0
            else None
        )
        record = {
            "id": self._id_factory(),
            "run_id": run_id,
            "skill": skill.name,
            "version": skill.version,
            "step_id": step.id,
            "capability": step.capability,
            "risk_level": step.risk_level,
            "status": "pending",
            "requested_by": user.get("username"),
            "department_id": user.get("department_id"),
            "reason": (
                f"high-risk capability {step.capability!r} requires human "
                "approval before it runs"
            ),
            "payload": {
                "inputs": _redact(inputs),
                "capability": step.capability,
                "skill": skill.qualified_name,
                "step": step.id,
                "requested_by": user.get("username"),
            },
            "decided_by": None,
            "decided_at": None,
            "comment": "",
            "expires_at": expires_at,
            "created_at": _iso(now),
        }
        return self._repository.create(record)

    def get(self, approval_id: str) -> dict[str, Any]:
        record = self._repository.get(approval_id)
        if record is None:
            raise ApprovalNotFoundError(
                f"approval {approval_id!r} was not found",
                details={"approval_id": approval_id},
            )
        return record

    def list(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        status: str | None = None,
        run_id: str | None = None,
        skill: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]:
        self.expire_due()
        return self._repository.list(
            limit=limit,
            offset=offset,
            status=status,
            run_id=run_id,
            skill=skill,
            department_id=department_id,
            department_scoped=department_scoped,
        )

    def count(
        self,
        *,
        status: str | None = None,
        run_id: str | None = None,
        skill: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        self.expire_due()
        return self._repository.count(
            status=status,
            run_id=run_id,
            skill=skill,
            department_id=department_id,
            department_scoped=department_scoped,
        )

    def decide(
        self,
        approval_id: str,
        *,
        status: str,
        decided_by: str,
        comment: str = "",
    ) -> dict[str, Any]:
        """Approve / reject a pending request, enforcing four-eyes + expiry."""
        record = self.get(approval_id)
        if record["status"] != "pending":
            raise ApprovalConflictError(
                f"approval {approval_id!r} is already {record['status']}",
                details={
                    "approval_id": approval_id,
                    "status": record["status"],
                },
            )
        if self._is_expired(record):
            self.expire_due()
            raise ApprovalExpiredError(
                f"approval {approval_id!r} expired before it was decided",
                details={"approval_id": approval_id},
            )
        requested_by = record.get("requested_by")
        if self._four_eyes and requested_by and decided_by == requested_by:
            raise ApprovalConflictError(
                "four-eyes principle: the requester cannot approve their own "
                "request",
                details={"approval_id": approval_id},
            )
        updated = self._repository.decide(
            approval_id,
            status=status,
            decided_by=decided_by,
            comment=comment,
            decided_at=self._now(),
        )
        if updated is None:  # pragma: no cover - get() just found it
            raise ApprovalNotFoundError(
                f"approval {approval_id!r} was not found",
                details={"approval_id": approval_id},
            )
        return updated

    def expire_due(self) -> int:
        return self._repository.expire_due(self._now())

    def is_expired(self, record: dict[str, Any]) -> bool:
        return self._is_expired(record)

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock(), UTC)

    def _is_expired(self, record: dict[str, Any]) -> bool:
        expires_at = _parse_iso(record.get("expires_at"))
        if expires_at is None:
            return False
        return expires_at <= self._now()


class QueueApprovalGate:
    """Approval gate backed by an :class:`ApprovalQueue`.

    Denies the first time (queueing the request), then honours an ``approved``
    decision for the same ``run_id`` / ``step_id``.  Everything else stays
    blocked, so no high-risk capability runs without a human decision.
    """

    def __init__(self, queue: ApprovalQueue) -> None:
        self._queue = queue

    @property
    def queue(self) -> ApprovalQueue:
        return self._queue

    def check(self, request: ApprovalRequest) -> ApprovalDecision:
        record = self._queue.lookup(request.run_id, request.step.id)
        if record is None:
            record = self._queue.request(
                run_id=request.run_id,
                skill=request.skill,
                step=request.step,
                inputs=request.inputs,
                user=request.user,
            )
        status = record["status"]
        if status == "approved":
            return ApprovalDecision(
                approved=True,
                approval_id=record["id"],
                reason=record.get("comment") or "approved by approver",
                metadata={
                    "status": status,
                    "decided_by": record.get("decided_by"),
                },
            )
        if status == "pending":
            if self._queue.is_expired(record):
                self._queue.expire_due()
                record = self._queue.lookup(request.run_id, request.step.id) or record
                status = record["status"]
            else:
                return ApprovalDecision(
                    approved=False,
                    approval_id=record["id"],
                    reason=(
                        "waiting for human approval of high-risk step "
                        f"{request.step.id!r}"
                    ),
                    metadata={"status": status},
                )
        return ApprovalDecision(
            approved=False,
            approval_id=record["id"],
            reason=(
                f"approval {status} for high-risk step {request.step.id!r}; "
                "the step was not executed"
            ),
            metadata={"status": status},
        )


# -- process-wide queue -----------------------------------------------------

_queue: ApprovalQueue | None = None
_queue_key: tuple[Any, ...] | None = None


def build_approval_repository(
    settings: SkillSettings | None = None,
) -> ApprovalRepository:
    """Choose the queue backend from configuration (never at import time)."""
    skills = settings or get_settings().skills
    if skills.approval_store == "postgres":
        if get_settings().database.configured:
            return PostgresApprovalRepository()
        logger.warning(
            "skills.approval_store=postgres but PostgreSQL is not configured; "
            "using the in-memory approval queue",
        )
    elif skills.approval_store != "memory":
        logger.warning(
            "unknown skills.approval_store=%r; using the in-memory approval "
            "queue (valid values: memory, postgres)",
            skills.approval_store,
        )
    return InMemoryApprovalRepository()


def get_approval_queue() -> ApprovalQueue:
    """Process-wide approval queue, rebuilt when its config changes."""
    global _queue, _queue_key
    settings = get_settings().skills
    key = (
        settings.approval_store,
        settings.approval_expiry_seconds,
        settings.four_eyes,
    )
    if _queue is None or _queue_key != key:
        _queue = ApprovalQueue(
            build_approval_repository(settings),
            four_eyes=settings.four_eyes,
            expiry_seconds=settings.approval_expiry_seconds,
        )
        _queue_key = key
    return _queue


def reset_approval_queue() -> None:
    """Drop the cached queue (tests / configuration reload)."""
    global _queue, _queue_key
    _queue = None
    _queue_key = None
