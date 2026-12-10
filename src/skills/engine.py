"""Skill execution engine (Phase 3.1).

Execution contract:

1. resolve a *published* skill version from the registry;
2. validate the run input against the skill's JSON Schema;
3. check the caller's skill-level permissions;
4. preflight capability dependencies;
5. run steps in declaration order, resolving ``$step`` / ``$input`` references;
6. ask the approval gate before any high-risk step and stop if it is denied;
7. audit every step and the run summary.

The engine never imports a concrete tool.  Capabilities are injected through
:class:`src.skills.capabilities.CapabilityRegistry`, which is what lets Phase 4
swap the blocking approval gate for a real queue without changing skills.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from src.core.config_loader import SkillSettings
from src.skills.approval import (
    ApprovalDecision,
    ApprovalGate,
    ApprovalRequest,
    BlockingApprovalGate,
)
from src.skills.capabilities import CapabilityRegistry, normalize_result
from src.skills.errors import (
    SkillDependencyError,
    SkillDisabledError,
    SkillPermissionError,
    SkillValidationError,
)
from src.skills.models import (
    CapabilityResult,
    SkillDefinition,
    SkillRunResult,
    SkillStep,
    SkillStepResult,
)
from src.skills.registry import SkillRegistry
from src.skills.validation import validate_inputs

logger = logging.getLogger("eae.skills.engine")

__all__ = ["SkillEngine"]

_SENSITIVE_KEYS = ("password", "secret", "token", "api_key", "apikey", "authorization")


class _ReferenceError(ValueError):
    """A ``$step`` / ``$input`` reference could not be resolved."""


class SkillEngine:
    """Validated, audited, approval-gated skill execution."""

    def __init__(
        self,
        registry: SkillRegistry,
        capabilities: CapabilityRegistry,
        settings: SkillSettings,
        *,
        approval_gate: ApprovalGate | None = None,
        audit_sink: Callable[[dict[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.time,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._registry = registry
        self._capabilities = capabilities
        self._settings = settings
        self._gate: ApprovalGate = approval_gate or BlockingApprovalGate()
        self._audit_sink = audit_sink
        self._clock = clock
        self._id_factory = id_factory or (lambda: uuid.uuid4().hex)
        self.audit_log: list[dict[str, Any]] = []

    # -- public surface -----------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self._settings.enabled)

    @property
    def gate(self) -> ApprovalGate:
        return self._gate

    def list_skills(self, *, include_unpublished: bool = False) -> list[SkillDefinition]:
        if not self.enabled:
            return []
        return self._registry.list(
            include_unpublished=include_unpublished
            or self._settings.allow_unpublished,
        )

    def get_skill(
        self,
        name: str,
        version: str | None = None,
        *,
        include_unpublished: bool = False,
    ) -> SkillDefinition:
        """Return one runnable skill version (raises when disabled / missing)."""
        if not self.enabled:
            raise SkillDisabledError("skill center is disabled")
        return self._registry.get(
            name,
            version,
            include_unpublished=include_unpublished
            or self._settings.allow_unpublished,
        )

    def run(
        self,
        skill_name: str,
        inputs: dict[str, Any] | None = None,
        *,
        user: dict[str, Any] | None = None,
        version: str | None = None,
        run_id: str | None = None,
    ) -> SkillRunResult:
        """Run one skill version and return a structured result.

        ``run_id`` may be supplied to resume an earlier run: the queue-backed
        approval gate honours an approval recorded for the same
        ``run_id`` / step.  When omitted a fresh id is generated, preserving
        the Phase 3 behaviour.
        """
        if not self.enabled:
            raise SkillDisabledError("skill center is disabled")

        skill = self._registry.get(
            skill_name,
            version,
            include_unpublished=self._settings.allow_unpublished,
        )
        if len(skill.steps) > max(1, self._settings.max_steps):
            raise SkillValidationError(
                f"skill {skill.qualified_name} declares {len(skill.steps)} steps, "
                f"above the configured limit of {self._settings.max_steps}",
            )

        clean_inputs = validate_inputs(skill.input_schema, inputs)
        self._authorize(skill, user)
        missing = self._preflight_dependencies(skill)

        run_id = (
            f"skill-{self._id_factory()}" if run_id is None else str(run_id)
        )
        started = time.perf_counter()
        outputs: dict[str, Any] = {}
        step_results: list[SkillStepResult] = []
        run_error: str | None = None
        status = "succeeded"

        for step in skill.steps:
            if step.capability in missing:
                step_results.append(
                    SkillStepResult(
                        step_id=step.id,
                        capability=step.capability,
                        status="skipped",
                        ok=False,
                        risk_level=step.risk_level,
                        error=f"capability {step.capability!r} is not registered",
                    ),
                )
                if step.required:
                    status = "partial"
                continue

            result = self._run_step(
                skill, step, run_id, clean_inputs, outputs, user,
            )
            step_results.append(result)

            if result.status == "skipped":
                if not result.ok and step.required:
                    status = "partial"
                continue
            if result.status == "approval_required":
                status = "approval_required"
                run_error = (
                    f"step {step.id!r} requires approval; run stopped before "
                    "executing it"
                )
                break
            if result.status == "succeeded":
                outputs[step.id] = result.data
                continue
            if result.status == "failed" and step.required and step.on_error == "fail":
                status = "failed"
                run_error = f"step {step.id!r} failed: {result.error}"
                break
            # Optional / skip-on-error step: remember a partial run.
            status = "partial"

        duration = _elapsed_ms(started)
        run = SkillRunResult(
            run_id=run_id,
            skill=skill.name,
            version=skill.version,
            status=status,
            ok=status == "succeeded",
            steps=step_results,
            output=outputs,
            error=run_error,
            duration_ms=duration,
        )
        self._audit_run(run, clean_inputs, user)
        return run

    # -- policy -------------------------------------------------------------

    def _authorize(
        self, skill: SkillDefinition, user: dict[str, Any] | None,
    ) -> None:
        # Anonymous legacy callers remain governed by the route auth mode,
        # matching the MCP Tool Center policy.
        if user is None or user.get("is_superuser"):
            return
        required = set(skill.permissions)
        present = set(user.get("permissions") or [])
        missing = sorted(required - present)
        if missing:
            raise SkillPermissionError(
                f"missing permission for {skill.qualified_name}: "
                + ", ".join(missing),
                details={"missing": missing},
            )

    def _preflight_dependencies(self, skill: SkillDefinition) -> set[str]:
        missing = {
            step.capability
            for step in skill.steps
            if not self._capabilities.has(step.capability)
        }
        blocking = [
            step
            for step in skill.steps
            if step.capability in missing and step.required and step.on_missing == "fail"
        ]
        if blocking:
            raise SkillDependencyError(
                f"skill {skill.qualified_name} requires unregistered "
                f"capabilities: {', '.join(sorted({s.capability for s in blocking}))}",
                details={
                    "missing": sorted({s.capability for s in blocking}),
                    "steps": [s.id for s in blocking],
                },
            )
        return missing

    # -- step execution -----------------------------------------------------

    def _run_step(
        self,
        skill: SkillDefinition,
        step: SkillStep,
        run_id: str,
        inputs: dict[str, Any],
        outputs: dict[str, Any],
        user: dict[str, Any] | None,
    ) -> SkillStepResult:
        started = time.perf_counter()
        if step.when is not None:
            try:
                condition = _resolve(step.when, inputs, outputs)
            except _ReferenceError as exc:
                return self._finish_step(
                    skill, step, run_id, user,
                    status="failed", ok=False, error=str(exc),
                    started=started, arguments={},
                )
            if not condition:
                return self._finish_step(
                    skill, step, run_id, user,
                    status="skipped", ok=True,
                    started=started, arguments={},
                )
        try:
            arguments = _resolve(step.input, inputs, outputs)
        except _ReferenceError as exc:
            return self._finish_step(
                skill, step, run_id, user,
                status="failed", ok=False, error=str(exc),
                started=started, arguments=step.input,
            )

        approval: ApprovalDecision | None = None
        if step.needs_approval:
            request = ApprovalRequest(
                run_id=run_id,
                skill=skill,
                step=step,
                inputs=inputs,
                user=user,
            )
            approval = self._check_approval(request)
            if not approval.approved:
                return self._finish_step(
                    skill, step, run_id, user,
                    status="approval_required", ok=False,
                    error=approval.reason or "approval required",
                    started=started, arguments=arguments,
                    approval=approval,
                )

        provider = self._capabilities.get(step.capability)
        if provider is None:  # pragma: no cover - preflight catches required ones
            return self._finish_step(
                skill, step, run_id, user,
                status="skipped", ok=False,
                error=f"capability {step.capability!r} is not registered",
                started=started, arguments=arguments, approval=approval,
            )

        try:
            raw = provider.call(arguments, user=user)
            result = normalize_result(raw)
        except Exception as exc:  # noqa: BLE001 - capability boundary
            logger.warning(
                "skill %s step %s (%s) failed",
                skill.qualified_name, step.id, step.capability, exc_info=True,
            )
            result = CapabilityResult(
                ok=False, error=f"{type(exc).__name__}: {exc}",
            )

        return self._finish_step(
            skill, step, run_id, user,
            status="succeeded" if result.ok else "failed",
            ok=result.ok,
            data=result.data,
            error=result.error,
            started=started,
            arguments=arguments,
            approval=approval,
            metadata=result.metadata,
        )

    def _check_approval(self, request: ApprovalRequest) -> ApprovalDecision:
        try:
            return self._gate.check(request)
        except Exception as exc:  # noqa: BLE001 - fail closed
            logger.warning("approval gate failed; blocking step", exc_info=True)
            return ApprovalDecision(
                approved=False,
                reason=f"approval gate failed: {type(exc).__name__}: {exc}",
            )

    def _finish_step(
        self,
        skill: SkillDefinition,
        step: SkillStep,
        run_id: str,
        user: dict[str, Any] | None,
        *,
        status: str,
        ok: bool,
        started: float,
        arguments: dict[str, Any],
        data: Any = None,
        error: str | None = None,
        approval: ApprovalDecision | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> SkillStepResult:
        result = SkillStepResult(
            step_id=step.id,
            capability=step.capability,
            status=status,
            ok=ok,
            risk_level=step.risk_level,
            data=data,
            error=error,
            duration_ms=_elapsed_ms(started),
            approval=approval.to_dict() if approval is not None else None,
        )
        self._audit(
            {
                "ts": self._clock(),
                "run_id": run_id,
                "skill": skill.name,
                "version": skill.version,
                "step_id": step.id,
                "capability": step.capability,
                "status": status,
                "ok": ok,
                "risk_level": step.risk_level,
                "approval_required": status == "approval_required",
                "duration_ms": result.duration_ms,
                "error": error,
                "user": (user or {}).get("username"),
                "input": _redact(arguments),
                "metadata": _redact(metadata or {}),
            },
        )
        return result

    # -- audit --------------------------------------------------------------

    def _audit_run(
        self,
        run: SkillRunResult,
        inputs: dict[str, Any],
        user: dict[str, Any] | None,
    ) -> None:
        self._audit(
            {
                "ts": self._clock(),
                "run_id": run.run_id,
                "skill": run.skill,
                "version": run.version,
                "step_id": None,
                "capability": None,
                "status": run.status,
                "ok": run.ok,
                "risk_level": None,
                "approval_required": run.approval_required,
                "duration_ms": run.duration_ms,
                "error": run.error,
                "user": (user or {}).get("username"),
                "input": _redact(inputs),
                "metadata": {"summary": True, "steps": len(run.steps)},
            },
        )

    def _audit(self, record: dict[str, Any]) -> None:
        self.audit_log.append(record)
        limit = max(1, self._settings.audit_limit)
        if len(self.audit_log) > limit:
            del self.audit_log[: len(self.audit_log) - limit]
        if self._audit_sink is not None:
            try:
                self._audit_sink(record)
            except Exception:  # noqa: BLE001 - audit must not break execution
                logger.warning("skill audit sink failed", exc_info=True)


def _resolve(
    value: Any,
    inputs: dict[str, Any],
    outputs: dict[str, Any],
) -> Any:
    """Recursively resolve ``$step`` / ``$input`` references."""
    if isinstance(value, dict):
        if "$step" in value:
            step_id = str(value["$step"])
            if step_id not in outputs:
                raise _ReferenceError(
                    f"reference to step {step_id!r} has no successful output",
                )
            return _traverse(outputs[step_id], str(value.get("path", "")))
        if "$input" in value:
            path = str(value["$input"])
            if path in inputs:
                return inputs[path]
            if "default" in value:
                return _resolve(value["default"], inputs, outputs)
            raise _ReferenceError(f"reference to input {path!r} is missing")
        return {key: _resolve(item, inputs, outputs) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve(item, inputs, outputs) for item in value]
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


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 2)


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
