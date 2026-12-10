"""Approval gate protocol for high-risk skill steps (Phase 3.1 / 4.1).

The engine asks a gate before invoking a high-risk step.  Phase 4.1 injects
:class:`src.skills.approval_queue.QueueApprovalGate` at runtime: it queues the
request, blocks until a human decides, then honours an ``approved`` decision on
resume.  :class:`BlockingApprovalGate` remains the fail-closed option for tests
and deployments that never want to execute high-risk steps automatically.

Keeping this an injected protocol lets Phase 4 swap gates without touching the
execution engine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from src.skills.models import SkillDefinition, SkillStep

__all__ = [
    "AllowAllApprovalGate",
    "ApprovalDecision",
    "ApprovalGate",
    "ApprovalRequest",
    "BlockingApprovalGate",
    "StaticApprovalGate",
]


@dataclass(frozen=True)
class ApprovalRequest:
    """Everything a gate needs to decide one high-risk step."""

    run_id: str
    skill: SkillDefinition
    step: SkillStep
    inputs: dict[str, Any]
    user: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "skill": self.skill.name,
            "version": self.skill.version,
            "step_id": self.step.id,
            "capability": self.step.capability,
            "risk_level": self.step.risk_level,
            "user": (self.user or {}).get("username"),
        }


@dataclass(frozen=True)
class ApprovalDecision:
    """Outcome of one approval check."""

    approved: bool
    approval_id: str | None = None
    reason: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "approved": self.approved,
            "approval_id": self.approval_id,
            "reason": self.reason,
            "metadata": self.metadata,
        }


@runtime_checkable
class ApprovalGate(Protocol):
    def check(self, request: ApprovalRequest) -> ApprovalDecision: ...


class BlockingApprovalGate:
    """Default gate: high-risk steps are blocked until Phase 4 exists."""

    def check(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(
            approved=False,
            reason=(
                "approval workflow is not implemented yet; high-risk step "
                f"{request.step.id!r} ({request.step.capability}) was not executed"
            ),
            metadata={"phase": "3.1", "risk_level": request.step.risk_level},
        )


class AllowAllApprovalGate:
    """Test / explicitly trusted gate that approves everything."""

    def __init__(self, reason: str = "approved by test gate") -> None:
        self._reason = reason

    def check(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(
            approved=True,
            approval_id=f"auto-{request.run_id}-{request.step.id}",
            reason=self._reason,
            metadata={"auto": True},
        )


class StaticApprovalGate:
    """Approval gate with a fixed answer (useful for integration wiring)."""

    def __init__(
        self,
        *,
        approved: bool,
        reason: str = "",
        approval_id: str | None = None,
    ) -> None:
        self._approved = approved
        self._reason = reason
        self._approval_id = approval_id

    def check(self, request: ApprovalRequest) -> ApprovalDecision:
        return ApprovalDecision(
            approved=self._approved,
            approval_id=self._approval_id,
            reason=self._reason,
        )
