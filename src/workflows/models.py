"""Workflow definition model (Phase 4.2).

A *workflow* is a versioned, declarative sequence of steps, where each step runs
one published skill.  This keeps the Phase 3 skill contract as the single
execution unit: a workflow orchestrates skills; a skill orchestrates
capabilities.

The definition is data (not arbitrary Python).  The runner resolves
``$input`` / ``$step`` references, asks the approval queue about high-risk
skill steps *before* executing anything, and pauses via LangGraph
``interrupt()`` until a human decides.

Run / event persistence is a separate concern (:mod:`src.workflows.store`); this
module only owns the immutable definition and its small value resolver.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from src.workflows.errors import (
    WorkflowNotFoundError,
    WorkflowValidationError,
)

__all__ = [
    "RUN_STATUSES",
    "TERMINAL_STATUSES",
    "WorkflowDefinition",
    "WorkflowRegistry",
    "WorkflowStep",
    "resolve_references",
    "try_resolve_condition",
]

# pending -> running -> (waiting_approval -> running)* -> succeeded|failed
# cancelled is reachable from pending / running / waiting_approval.
RUN_STATUSES = (
    "pending",
    "running",
    "waiting_approval",
    "succeeded",
    "failed",
    "cancelled",
)
TERMINAL_STATUSES = ("succeeded", "failed", "cancelled")


@dataclass(frozen=True)
class WorkflowStep:
    """One skill invocation inside a workflow."""

    id: str
    skill: str
    version: str | None = None
    description: str = ""
    inputs: dict[str, Any] = field(default_factory=dict)
    # Optional guard: when it resolves to a falsy value the step is skipped.
    when: Any = None
    # Runtime failure policy: ``fail`` aborts the run, ``skip`` continues.
    on_error: str = "fail"

    def __post_init__(self) -> None:
        if not self.id or not str(self.id).strip():
            raise WorkflowValidationError("workflow step id must be non-empty")
        if not self.skill or not str(self.skill).strip():
            raise WorkflowValidationError(
                f"workflow step {self.id!r} must name a skill",
            )
        if self.on_error not in {"fail", "skip"}:
            raise WorkflowValidationError(
                f"workflow step {self.id!r} has invalid on_error "
                f"{self.on_error!r} (fail|skip)",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "skill": self.skill,
            "version": self.version,
            "description": self.description,
            "inputs": self.inputs,
            "when": self.when,
            "on_error": self.on_error,
        }


@dataclass
class WorkflowDefinition:
    """Versioned workflow contract."""

    key: str
    name: str
    version: int = 1
    description: str = ""
    steps: list[WorkflowStep] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.key or not str(self.key).strip():
            raise WorkflowValidationError("workflow key must be non-empty")
        if not self.name or not str(self.name).strip():
            raise WorkflowValidationError(
                f"workflow {self.key!r} must declare a name",
            )
        if int(self.version) <= 0:
            raise WorkflowValidationError(
                f"workflow {self.key!r} version must be positive",
            )
        if not self.steps:
            raise WorkflowValidationError(
                f"workflow {self.key!r} must declare at least one step",
            )
        seen: set[str] = set()
        for step in self.steps:
            if step.id in seen:
                raise WorkflowValidationError(
                    f"workflow {self.key!r} has duplicate step id {step.id!r}",
                )
            seen.add(step.id)

    @property
    def qualified_name(self) -> str:
        return f"{self.key}@{self.version}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "name": self.name,
            "version": self.version,
            "qualified_name": self.qualified_name,
            "description": self.description,
            "steps": [step.to_dict() for step in self.steps],
        }


class WorkflowRegistry:
    """In-process registry of workflow definitions (latest version wins)."""

    def __init__(self) -> None:
        self._versions: dict[str, dict[int, WorkflowDefinition]] = {}
        self._lock = threading.RLock()

    def register(self, definition: WorkflowDefinition) -> WorkflowDefinition:
        with self._lock:
            self._versions.setdefault(definition.key, {})[
                definition.version
            ] = definition
        return definition

    def get(self, key: str, version: int | None = None) -> WorkflowDefinition:
        with self._lock:
            versions = dict(self._versions.get(key, {}))
        if not versions:
            raise WorkflowNotFoundError(
                f"workflow {key!r} was not found",
                details={"key": key},
            )
        if version is None:
            return versions[max(versions)]
        if version not in versions:
            raise WorkflowNotFoundError(
                f"workflow {key!r} version {version} was not found",
                details={"key": key, "version": version},
            )
        return versions[version]

    def list(self) -> list[WorkflowDefinition]:
        with self._lock:
            return [
                versions[max(versions)]
                for versions in self._versions.values()
                if versions
            ]

    def clear(self) -> None:
        with self._lock:
            self._versions.clear()


class _ReferenceError(ValueError):
    pass


def resolve_references(
    value: Any,
    inputs: dict[str, Any],
    results: dict[str, Any],
) -> Any:
    """Recursively resolve ``$input`` / ``$step`` references.

    ``$input`` reads a workflow-level input; ``$step`` reads a previously
    completed workflow step result and optionally traverses a dotted ``path``.
    Missing references raise :class:`WorkflowValidationError` so a bad binding
    fails fast instead of silently passing ``None`` to a skill.
    """

    try:
        return _resolve(value, inputs, results)
    except _ReferenceError as exc:
        raise WorkflowValidationError(str(exc)) from exc


def try_resolve_condition(
    condition: Any,
    inputs: dict[str, Any],
    results: dict[str, Any],
) -> tuple[bool, bool]:
    """Resolve a step guard.

    Returns ``(value, resolved)``.  ``resolved`` is ``False`` when the guard
    depends on a result that is not available yet; callers treat that as
    "assume it may run" so a high-risk step is never silently skipped past
    approval.
    """

    try:
        return bool(_resolve(condition, inputs, results)), True
    except _ReferenceError:
        return False, False


def _resolve(value: Any, inputs: dict[str, Any], results: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        if "$step" in value:
            step_id = str(value["$step"])
            if step_id not in results:
                raise _ReferenceError(
                    f"reference to workflow step {step_id!r} has no result yet",
                )
            data = results[step_id]
            if isinstance(data, dict) and "output" in data:
                # A stored workflow step result: traverse its ``output``.
                data = data.get("output")
            return _traverse(data, str(value.get("path", "")))
        if "$input" in value:
            path = str(value["$input"])
            if path in inputs:
                return inputs[path]
            if "default" in value:
                return _resolve(value["default"], inputs, results)
            raise _ReferenceError(f"reference to workflow input {path!r} is missing")
        return {
            key: _resolve(item, inputs, results) for key, item in value.items()
        }
    if isinstance(value, list):
        return [_resolve(item, inputs, results) for item in value]
    return value


def _traverse(value: Any, path: str) -> Any:
    if not path:
        return value
    current = value
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
            continue
        if isinstance(current, list):
            try:
                current = current[int(part)]
                continue
            except (ValueError, IndexError) as exc:
                raise _ReferenceError(
                    f"path {path!r} cannot index list with {part!r}",
                ) from exc
        raise _ReferenceError(f"path {path!r} not found")
    return current
