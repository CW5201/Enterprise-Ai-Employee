"""Skill Center data model (Phase 3.1).

A *skill* is a versioned, declarative workflow over named capabilities.  It is
deliberately data (not arbitrary Python): every step names one capability, its
static arguments, and its risk.  The engine validates the run input against the
skill's JSON Schema, resolves capability providers, enforces the approval gate
for high-risk steps, and audits every step.

``SkillDefinition`` instances are mutable only for lifecycle transitions
(``status`` / timestamps); the registry owns those transitions so callers
cannot silently mutate a published contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.skills.errors import SkillValidationError

__all__ = [
    "CapabilityResult",
    "SkillDefinition",
    "SkillRunResult",
    "SkillStep",
    "SkillStepResult",
    "RISK_ORDER",
    "max_risk",
    "risk_at_least",
    "SKILL_STATUSES",
]

RISK_ORDER = {"low": 0, "medium": 1, "high": 2}
SKILL_STATUSES = ("draft", "published", "deprecated", "disabled")


def max_risk(*levels: str) -> str:
    """Return the highest risk level among ``levels`` (unknown -> low)."""
    ranked = max(levels or ("low",), key=lambda value: RISK_ORDER.get(value, 0))
    return ranked if ranked in RISK_ORDER else "low"


def risk_at_least(level: str, threshold: str) -> bool:
    return RISK_ORDER.get(level, 0) >= RISK_ORDER.get(threshold, 99)


@dataclass
class SkillStep:
    """One capability invocation inside a skill."""

    id: str
    capability: str
    description: str = ""
    input: dict[str, Any] = field(default_factory=dict)
    risk_level: str = "low"
    requires_approval: bool = False
    required: bool = True
    # Optional guard: when it resolves to a falsy value the step is skipped
    # (e.g. ``{"$input": "send_email", "default": false}``).
    when: Any = None
    # Missing capability: ``fail`` aborts the run, ``skip`` records a skipped
    # step and continues (used for optional enrichments such as charts).
    on_missing: str = "fail"
    # Runtime failure: ``fail`` aborts, ``skip`` continues.
    on_error: str = "fail"

    def __post_init__(self) -> None:
        if not self.id or not str(self.id).strip():
            raise SkillValidationError("skill step id must be non-empty")
        if not self.capability or not str(self.capability).strip():
            raise SkillValidationError(
                f"skill step {self.id!r} must declare a capability",
            )
        if self.risk_level not in RISK_ORDER:
            raise SkillValidationError(
                f"skill step {self.id!r} has invalid risk_level "
                f"{self.risk_level!r} (low|medium|high)",
            )
        if self.on_missing not in {"fail", "skip"}:
            raise SkillValidationError(
                f"skill step {self.id!r} has invalid on_missing "
                f"{self.on_missing!r} (fail|skip)",
            )
        if self.on_error not in {"fail", "skip"}:
            raise SkillValidationError(
                f"skill step {self.id!r} has invalid on_error "
                f"{self.on_error!r} (fail|skip)",
            )

    @property
    def is_high_risk(self) -> bool:
        return self.risk_level == "high"

    @property
    def needs_approval(self) -> bool:
        return self.requires_approval or self.is_high_risk


@dataclass
class SkillDefinition:
    """Versioned skill contract plus its declarative steps."""

    name: str
    version: str = "1.0.0"
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    steps: list[SkillStep] = field(default_factory=list)
    permissions: tuple[str, ...] = ()
    risk_level: str = "low"
    status: str = "published"
    tags: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0
    published_at: float = 0.0
    deprecated_at: float = 0.0

    def __post_init__(self) -> None:
        if not self.name or not str(self.name).strip():
            raise SkillValidationError("skill name must be non-empty")
        if not self.version or not str(self.version).strip():
            raise SkillValidationError(
                f"skill {self.name!r} must declare a version",
            )
        if self.status not in SKILL_STATUSES:
            raise SkillValidationError(
                f"skill {self.name!r} has invalid status {self.status!r} "
                f"({', '.join(SKILL_STATUSES)})",
            )
        if self.risk_level not in RISK_ORDER:
            raise SkillValidationError(
                f"skill {self.name!r} has invalid risk_level "
                f"{self.risk_level!r} (low|medium|high)",
            )
        if not self.steps:
            raise SkillValidationError(
                f"skill {self.name!r} must declare at least one step",
            )
        seen: set[str] = set()
        for step in self.steps:
            if step.id in seen:
                raise SkillValidationError(
                    f"skill {self.name!r} has duplicate step id {step.id!r}",
                )
            seen.add(step.id)

    @property
    def qualified_name(self) -> str:
        return f"{self.name}@{self.version}"

    @property
    def required_capabilities(self) -> tuple[str, ...]:
        """Unique capability names in declaration order."""
        ordered: list[str] = []
        for step in self.steps:
            if step.capability not in ordered:
                ordered.append(step.capability)
        return tuple(ordered)

    @property
    def effective_risk(self) -> str:
        return max_risk(self.risk_level, *(step.risk_level for step in self.steps))

    @property
    def requires_approval(self) -> bool:
        return self.risk_level == "high" or any(
            step.needs_approval for step in self.steps
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "qualified_name": self.qualified_name,
            "description": self.description,
            "input_schema": self.input_schema,
            "output_schema": self.output_schema,
            "permissions": list(self.permissions),
            "risk_level": self.risk_level,
            "effective_risk": self.effective_risk,
            "requires_approval": self.requires_approval,
            "status": self.status,
            "tags": list(self.tags),
            "metadata": self.metadata,
            "created_at": self.created_at,
            "published_at": self.published_at,
            "deprecated_at": self.deprecated_at,
            "steps": [
                {
                    "id": step.id,
                    "capability": step.capability,
                    "description": step.description,
                    "input": step.input,
                    "risk_level": step.risk_level,
                    "requires_approval": step.requires_approval,
                    "required": step.required,
                    "when": step.when,
                    "on_missing": step.on_missing,
                    "on_error": step.on_error,
                }
                for step in self.steps
            ],
        }


@dataclass
class CapabilityResult:
    """Uniform result envelope returned by a capability provider."""

    ok: bool
    data: Any = None
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SkillStepResult:
    """Outcome of one declared step."""

    step_id: str
    capability: str
    status: str  # succeeded | failed | skipped | approval_required
    ok: bool = False
    risk_level: str = "low"
    data: Any = None
    error: str | None = None
    duration_ms: float = 0.0
    approval: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "capability": self.capability,
            "status": self.status,
            "ok": self.ok,
            "risk_level": self.risk_level,
            "data": self.data,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "approval": self.approval,
        }


@dataclass
class SkillRunResult:
    """Aggregate outcome of one skill execution."""

    run_id: str
    skill: str
    version: str
    status: str  # succeeded | failed | approval_required
    ok: bool
    steps: list[SkillStepResult] = field(default_factory=list)
    output: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    duration_ms: float = 0.0

    @property
    def qualified_name(self) -> str:
        return f"{self.skill}@{self.version}"

    @property
    def approval_required(self) -> bool:
        return self.status == "approval_required"

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "skill": self.skill,
            "version": self.version,
            "qualified_name": self.qualified_name,
            "status": self.status,
            "ok": self.ok,
            "steps": [step.to_dict() for step in self.steps],
            "output": self.output,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "approval_required": self.approval_required,
        }
