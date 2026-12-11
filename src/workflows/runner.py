"""Resumable workflow runner (Phase 4.2).

Each workflow step is one LangGraph node that runs a published skill.  Before a
skill runs, the runner inspects its *declared* high-risk steps and asks the
Phase 4.1 approval queue for a decision on every one that could execute.  If any
decision is still ``pending`` the node calls ``interrupt()`` and the graph
pauses; a human approves/rejects through ``/api/approvals``; ``resume`` sends
``Command(resume=...)`` and the node re-validates the queue.

Why pre-approve the whole skill instead of re-running it:

* a skill is the atomic unit of side effects here; re-running a partially
  executed skill after a later interrupt could resend the first email;
* pre-approving every high-risk step that *could* run (conditions that depend on
  not-yet-produced outputs are treated as "may run") means the skill runs
  **exactly once** after all its approvals are granted.

A high-risk step that unexpectedly surfaces at execution time is treated as a
failure rather than an interrupt, because resuming would re-execute the skill
and risk a duplicate side effect.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from src.core.config_loader import WorkflowSettings
from src.skills.approval_queue import ApprovalQueue
from src.skills.engine import SkillEngine
from src.skills.errors import SkillError
from src.skills.models import SkillDefinition, SkillStep
from src.workflows.errors import (
    WorkflowConflictError,
    WorkflowResumeError,
    WorkflowValidationError,
)
from src.workflows.models import (
    TERMINAL_STATUSES,
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowStep,
    resolve_references,
    try_resolve_condition,
)
from src.workflows.saver import CheckpointerFactory
from src.workflows.store import WorkflowRepository

logger = logging.getLogger("eae.workflows.runner")

__all__ = ["WorkflowRunner", "WorkflowState"]

_SENSITIVE_KEYS = ("password", "secret", "token", "api_key", "apikey", "authorization")


class WorkflowState(TypedDict, total=False):
    """Graph state persisted by the checkpointer."""

    results: dict[str, Any]
    status: str
    current_step: str | None
    error: str | None


def _iso(clock: Callable[[], float]) -> str:
    return datetime.fromtimestamp(clock(), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def _route_after(state: WorkflowState) -> str:
    status = state.get("status")
    if status in TERMINAL_STATUSES:
        return "end"
    if status == "waiting_approval":
        # A resumed node that still has pending approvals returns this status;
        # the conditional edge loops back into the same node so the *next*
        # ``interrupt()`` is a fresh pause.  A node can pause at most once per
        # execution (LangGraph matches interrupts positionally), so a self-loop
        # is what lets one workflow step wait for several approvals in turn.
        return "again"
    return "next"


@dataclass
class _RunContext:
    """Per-invocation context shared by the graph nodes."""

    store: WorkflowRepository
    run_id: str
    thread_id: str
    definition: WorkflowDefinition
    inputs: dict[str, Any]
    user: dict[str, Any] | None
    engine: SkillEngine
    queue: ApprovalQueue
    clock: Callable[[], float]
    id_factory: Callable[[], str]

    def emit(
        self,
        event_type: str,
        *,
        step_id: str | None = None,
        status: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        self.store.add_event(
            {
                "id": self.id_factory(),
                "run_id": self.run_id,
                "type": event_type,
                "step_id": step_id,
                "status": status,
                "data": _redact(data or {}),
                "created_at": _iso(self.clock),
            }
        )

    def update(self, **fields: Any) -> dict[str, Any] | None:
        return self.store.update_run(self.run_id, fields)

    def skill_run_id(self, step_id: str) -> str:
        return f"{self.run_id}:{step_id}"[:128]


class WorkflowRunner:
    """Start / resume / cancel / retry resumable workflows."""

    def __init__(
        self,
        store: WorkflowRepository,
        registry: WorkflowRegistry,
        engine: SkillEngine,
        queue: ApprovalQueue,
        settings: WorkflowSettings,
        *,
        clock: Callable[[], float] | None = None,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._store = store
        self._registry = registry
        self._engine = engine
        self._queue = queue
        self._settings = settings
        self._clock = clock or (lambda: datetime.now(UTC).timestamp())
        self._id_factory = id_factory or (lambda: uuid.uuid4().hex)
        self._checkpointer = CheckpointerFactory(settings)

    # -- public reads -------------------------------------------------------

    @property
    def registry(self) -> WorkflowRegistry:
        return self._registry

    @property
    def store(self) -> WorkflowRepository:
        return self._store

    def list_definitions(self) -> list[WorkflowDefinition]:
        return self._registry.list()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        return self._store.get_run(run_id)

    def list_runs(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self._store.list_runs(*args, **kwargs)

    def events(self, run_id: str, limit: int = 500, offset: int = 0) -> list[dict[str, Any]]:
        return self._store.list_events(run_id, limit=limit, offset=offset)

    # -- lifecycle ----------------------------------------------------------

    async def start(
        self,
        definition: WorkflowDefinition,
        inputs: dict[str, Any] | None = None,
        *,
        user: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        retry_of: str | None = None,
    ) -> dict[str, Any]:
        """Create and run a workflow.  A duplicate idempotency key is a no-op."""
        if len(definition.steps) > max(1, self._settings.max_steps):
            raise WorkflowValidationError(
                f"workflow {definition.qualified_name} declares "
                f"{len(definition.steps)} steps, above the configured limit of "
                f"{self._settings.max_steps}",
            )
        run_id = self._id_factory()
        now = _iso(self._clock)
        record = {
            "id": run_id,
            "department_id": (user or {}).get("department_id"),
            "workflow_key": definition.key,
            "workflow_name": definition.name,
            "definition_version": definition.version,
            "status": "pending",
            "current_step": None,
            "thread_id": run_id,
            "idempotency_key": idempotency_key,
            "retry_of": retry_of,
            "inputs": dict(inputs or {}),
            "results": {},
            "error": None,
            "requested_by": (user or {}).get("username"),
            "created_at": now,
            "updated_at": now,
            "completed_at": None,
        }
        run, created = self._store.create_run(record)
        if not created:
            # Idempotent replay: return the original run, execute nothing.
            return run

        context = _RunContext(
            store=self._store,
            run_id=run_id,
            thread_id=record["thread_id"],
            definition=definition,
            inputs=dict(inputs or {}),
            user=user,
            engine=self._engine,
            queue=self._queue,
            clock=self._clock,
            id_factory=self._id_factory,
        )
        context.emit(
            "run_started",
            status="pending",
            data={
                "workflow": definition.qualified_name,
                "steps": [step.id for step in definition.steps],
            },
        )
        self._store.update_run(run_id, {"status": "running"})
        initial: WorkflowState = {
            "results": {},
            "status": "running",
            "current_step": None,
            "error": None,
        }
        return await self._invoke(
            context, initial, resume=False, prior_status="pending",
        )

    async def resume(
        self,
        run_id: str,
        *,
        user: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Continue a ``waiting_approval`` (or crashed ``running``) run."""
        run = self._require_run(run_id)
        if run["status"] in TERMINAL_STATUSES:
            raise WorkflowConflictError(
                f"run {run_id!r} is already {run['status']}",
                details={"run_id": run_id, "status": run["status"]},
            )
        definition = self._definition_for(run)
        context = _RunContext(
            store=self._store,
            run_id=run_id,
            thread_id=run["thread_id"],
            definition=definition,
            inputs=dict(run.get("inputs") or {}),
            user=user,
            engine=self._engine,
            queue=self._queue,
            clock=self._clock,
            id_factory=self._id_factory,
        )
        async with self._checkpointer.open() as saver:
            graph = self._build_graph(context, saver)
            config = {"configurable": {"thread_id": run["thread_id"]}}
            snapshot = await graph.aget_state(config)
            if not snapshot.values and not snapshot.next:
                raise WorkflowResumeError(
                    "no checkpoint is available for this run; it cannot be "
                    "resumed after a restart without WORKFLOWS_CHECKPOINTER="
                    "postgres",
                    details={"run_id": run_id},
                )
            context.emit(
                "run_resumed",
                status=run["status"],
                data={"resumed_by": (user or {}).get("username")},
            )
            self._store.update_run(run_id, {"status": "running"})
            resume_value: Any = Command(resume={"resumed_by": (user or {}).get("username")})
            if not snapshot.next:
                # No pending interrupt: continue from the last checkpoint.
                resume_value = None
            try:
                await graph.ainvoke(resume_value, config)
            except Exception as exc:  # noqa: BLE001 - persist the failure
                self._mark_failed(context, exc)
                raise
            snapshot = await graph.aget_state(config)
        return self._finalize(context, snapshot, prior_status=run["status"])

    def cancel(self, run_id: str) -> dict[str, Any]:
        """Cancel a non-terminal run; idempotent when already cancelled."""
        run = self._require_run(run_id)
        if run["status"] == "cancelled":
            return run
        if run["status"] in ("succeeded", "failed"):
            raise WorkflowConflictError(
                f"run {run_id!r} is already {run['status']}",
                details={"run_id": run_id, "status": run["status"]},
            )
        now = _iso(self._clock)
        updated = self._store.update_run(
            run_id,
            {"status": "cancelled", "completed_at": now},
        )
        self._store.add_event(
            {
                "id": self._id_factory(),
                "run_id": run_id,
                "type": "run_cancelled",
                "step_id": None,
                "status": "cancelled",
                "data": {"previous_status": run["status"]},
                "created_at": now,
            }
        )
        if updated is None:  # pragma: no cover - _require_run just found it
            raise WorkflowConflictError(f"run {run_id!r} vanished")
        return updated

    async def retry(
        self,
        run_id: str,
        *,
        user: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Start a fresh run cloning a failed / cancelled run's definition."""
        run = self._require_run(run_id)
        if run["status"] not in ("failed", "cancelled"):
            raise WorkflowConflictError(
                f"run {run_id!r} is {run['status']}; only failed or cancelled "
                "runs can be retried",
                details={"run_id": run_id, "status": run["status"]},
            )
        definition = self._definition_for(run)
        self._store.add_event(
            {
                "id": self._id_factory(),
                "run_id": run_id,
                "type": "run_retried",
                "step_id": None,
                "status": run["status"],
                "data": {"requested_by": (user or {}).get("username")},
                "created_at": _iso(self._clock),
            }
        )
        return await self.start(
            definition,
            dict(run.get("inputs") or {}),
            user=user,
            retry_of=run_id,
        )

    # -- graph --------------------------------------------------------------

    def _build_graph(self, context: _RunContext, saver: Any) -> Any:
        definition = context.definition
        graph: StateGraph = StateGraph(WorkflowState)
        names: list[str] = []
        for index, step in enumerate(definition.steps):
            name = f"step_{index}"
            graph.add_node(name, self._make_node(context, step))
            names.append(name)
        graph.add_edge(START, names[0])
        for index, name in enumerate(names):
            target = names[index + 1] if index + 1 < len(names) else END
            graph.add_conditional_edges(
                name,
                _route_after,
                {"next": target, "end": END, "again": name},
            )
        return graph.compile(checkpointer=saver)

    def _make_node(
        self,
        context: _RunContext,
        step: WorkflowStep,
    ) -> Callable[[WorkflowState], Any]:
        async def node(state: WorkflowState) -> WorkflowState:
            results = dict(state.get("results") or {})

            if step.when is not None:
                allowed, resolved = try_resolve_condition(
                    step.when, context.inputs, results,
                )
                if resolved and not allowed:
                    context.emit(
                        "step_skipped", step_id=step.id, status="skipped",
                    )
                    results[step.id] = {
                        "step_id": step.id,
                        "skill": step.skill,
                        "status": "skipped",
                        "ok": True,
                        "output": {},
                        "error": None,
                    }
                    return {
                        "results": results,
                        "current_step": step.id,
                        "status": "running",
                    }

            try:
                step_inputs = resolve_references(
                    step.inputs, context.inputs, results,
                )
                skill = context.engine.get_skill(step.skill, step.version)
            except SkillError as exc:
                return self._fail_step(
                    context, results, step, f"{type(exc).__name__}: {exc}",
                )

            records = self._ensure_approvals(context, skill, step, step_inputs)
            failure = self._approval_failure(context, results, step, records)
            if failure is not None:
                return failure
            pending = [r for r in records if r["status"] == "pending"]
            if pending:
                approval_ids = [r["id"] for r in pending]
                context.update(current_step=step.id)
                context.emit(
                    "approval_required",
                    step_id=step.id,
                    status="waiting_approval",
                    data={
                        "skill": skill.qualified_name,
                        "approval_ids": approval_ids,
                    },
                )
                # Exactly one ``interrupt()`` per node execution: LangGraph
                # matches resume values positionally, so a node that pauses
                # twice in one execution would mis-deliver the decision.
                interrupt(
                    {
                        "run_id": context.run_id,
                        "step_id": step.id,
                        "skill": skill.qualified_name,
                        "approval_ids": approval_ids,
                    }
                )
                # Resumed: re-read the queue.  If some approvals are still
                # pending, return ``waiting_approval`` so the conditional edge
                # loops back into this node for a fresh pause.
                records = self._ensure_approvals(
                    context, skill, step, step_inputs,
                )
                failure = self._approval_failure(
                    context, results, step, records,
                )
                if failure is not None:
                    return failure
                if any(r["status"] == "pending" for r in records):
                    return {
                        "results": results,
                        "current_step": step.id,
                        "status": "waiting_approval",
                    }

            context.emit(
                "step_started",
                step_id=step.id,
                status="running",
                data={"skill": skill.qualified_name},
            )
            try:
                result = await asyncio.to_thread(
                    _run_engine,
                    context.engine,
                    step.skill,
                    step_inputs,
                    context.user,
                    step.version,
                    context.skill_run_id(step.id),
                )
            except Exception as exc:  # noqa: BLE001 - capability boundary
                logger.warning(
                    "workflow step %s failed to execute", step.id, exc_info=True,
                )
                return self._fail_step(
                    context, results, step, f"{type(exc).__name__}: {exc}",
                )

            results[step.id] = {
                "step_id": step.id,
                "skill": result.skill,
                "version": result.version,
                "status": result.status,
                "ok": result.ok,
                "output": result.output,
                "error": result.error,
                "skill_run_id": result.run_id,
                "steps": [s.to_dict() for s in result.steps],
            }

            if result.status == "approval_required":
                # Should not happen (we pre-approve every high-risk step that
                # could run).  Resuming would re-execute the skill and risk a
                # duplicate side effect, so fail safe instead.
                context.emit(
                    "step_failed",
                    step_id=step.id,
                    status="failed",
                    data={"reason": "unexpected approval requirement"},
                )
                return {
                    "results": results,
                    "current_step": step.id,
                    "status": "failed",
                    "error": (
                        "an unapproved high-risk step surfaced at execution "
                        "time; start a new run"
                    ),
                }
            if result.status == "failed" and step.on_error == "fail":
                context.emit(
                    "step_failed",
                    step_id=step.id,
                    status="failed",
                    data={"error": result.error},
                )
                return {
                    "results": results,
                    "current_step": step.id,
                    "status": "failed",
                    "error": result.error,
                }

            context.emit(
                "step_succeeded" if result.ok else "step_partial",
                step_id=step.id,
                status=result.status,
                data={"ok": result.ok, "error": result.error},
            )
            return {
                "results": results,
                "current_step": step.id,
                "status": "running",
            }

        return node

    def _approval_failure(
        self,
        context: _RunContext,
        results: dict[str, Any],
        step: WorkflowStep,
        records: list[dict[str, Any]],
    ) -> WorkflowState | None:
        """Fail the step when any required approval was rejected / expired."""
        blocked = [
            r for r in records if r["status"] in ("rejected", "expired")
        ]
        if not blocked:
            return None
        context.emit(
            "step_failed",
            step_id=step.id,
            status="failed",
            data={
                "reason": "approval rejected or expired",
                "approval_ids": [r["id"] for r in blocked],
            },
        )
        return self._fail_step(
            context,
            results,
            step,
            "approval rejected or expired; the step was not executed",
        )

    def _ensure_approvals(
        self,
        context: _RunContext,
        skill: SkillDefinition,
        step: WorkflowStep,
        step_inputs: dict[str, Any],
    ) -> list[dict[str, Any]]:
        run_id = context.skill_run_id(step.id)
        records: list[dict[str, Any]] = []
        for skill_step in skill.steps:
            if not self._may_need_approval(skill_step, step_inputs):
                continue
            record = context.queue.lookup(run_id, skill_step.id)
            if record is None:
                record = context.queue.request(
                    run_id=run_id,
                    skill=skill,
                    step=skill_step,
                    inputs=step_inputs,
                    user=context.user,
                )
            records.append(record)
        return records

    @staticmethod
    def _may_need_approval(
        skill_step: SkillStep,
        step_inputs: dict[str, Any],
    ) -> bool:
        if not skill_step.needs_approval:
            return False
        if skill_step.when is None:
            return True
        allowed, resolved = try_resolve_condition(
            skill_step.when, step_inputs, {},
        )
        # If the guard depends on a not-yet-produced output we cannot prove it
        # is skipped, so require approval (deny-safe).
        return (not resolved) or allowed

    # -- invocation / persistence ------------------------------------------

    async def _invoke(
        self,
        context: _RunContext,
        initial: WorkflowState,
        *,
        resume: bool,
        prior_status: str,
    ) -> dict[str, Any]:
        async with self._checkpointer.open() as saver:
            graph = self._build_graph(context, saver)
            config = {"configurable": {"thread_id": context.thread_id}}
            try:
                if resume:
                    await graph.ainvoke(
                        Command(resume={"resumed_by": (context.user or {}).get("username")}),
                        config,
                    )
                else:
                    await graph.ainvoke(initial, config)
            except Exception as exc:  # noqa: BLE001 - persist the failure
                self._mark_failed(context, exc)
                raise
            snapshot = await graph.aget_state(config)
        return self._finalize(context, snapshot, prior_status=prior_status)

    def _finalize(
        self,
        context: _RunContext,
        snapshot: Any,
        *,
        prior_status: str,
    ) -> dict[str, Any]:
        values = dict(getattr(snapshot, "values", {}) or {})
        interrupted = bool(getattr(snapshot, "next", ()))
        state_status = values.get("status", "running")
        results = values.get("results") or {}
        current_step = values.get("current_step")
        error = values.get("error")

        if interrupted and not current_step:
            current_step = self._interrupted_step(context, snapshot)

        if interrupted:
            status = "waiting_approval"
            completed_at = None
        elif state_status == "failed":
            status = "failed"
            completed_at = _iso(self._clock)
        else:
            status = "succeeded"
            completed_at = _iso(self._clock)

        updated = self._store.update_run(
            context.run_id,
            {
                "status": status,
                "current_step": current_step,
                "results": results,
                "error": error,
                "completed_at": completed_at,
            },
        )
        if status == "waiting_approval":
            if prior_status != "waiting_approval":
                context.emit(
                    "run_waiting_approval",
                    status=status,
                    data={"current_step": current_step},
                )
        elif status == "failed":
            context.emit(
                "run_failed", status=status, data={"error": error},
            )
        else:
            context.emit(
                "run_succeeded",
                status=status,
                data={
                    "steps": [
                        step.id for step in context.definition.steps
                    ],
                },
            )
        if updated is None:  # pragma: no cover - run row created above
            raise WorkflowConflictError(
                f"run {context.run_id!r} vanished while finalizing",
            )
        return updated

    def _interrupted_step(self, context: _RunContext, snapshot: Any) -> str | None:
        """Map the pending graph node (``step_N``) back to the workflow step id."""
        for task in getattr(snapshot, "tasks", ()) or ():
            name = str(getattr(task, "name", ""))
            if not name.startswith("step_"):
                continue
            try:
                index = int(name.split("_", 1)[1])
                return context.definition.steps[index].id
            except (ValueError, IndexError):
                continue
        return None

    def _mark_failed(self, context: _RunContext, exc: BaseException) -> None:
        message = f"{type(exc).__name__}: {exc}"
        self._store.update_run(
            context.run_id,
            {
                "status": "failed",
                "error": message,
                "completed_at": _iso(self._clock),
            },
        )
        context.emit(
            "run_failed", status="failed", data={"error": message},
        )

    def _fail_step(
        self,
        context: _RunContext,
        results: dict[str, Any],
        step: WorkflowStep,
        error: str,
    ) -> WorkflowState:
        context.emit(
            "step_failed",
            step_id=step.id,
            status="failed",
            data={"error": error},
        )
        results[step.id] = {
            "step_id": step.id,
            "skill": step.skill,
            "status": "failed",
            "ok": False,
            "output": {},
            "error": error,
        }
        return {
            "results": results,
            "current_step": step.id,
            "status": "failed",
            "error": error,
        }

    def _require_run(self, run_id: str) -> dict[str, Any]:
        run = self._store.get_run(run_id)
        if run is None:
            from src.workflows.errors import WorkflowNotFoundError

            raise WorkflowNotFoundError(
                f"workflow run {run_id!r} was not found",
                details={"run_id": run_id},
            )
        return run

    def _definition_for(self, run: dict[str, Any]) -> WorkflowDefinition:
        return self._registry.get(
            run["workflow_key"], run.get("definition_version"),
        )


def _run_engine(
    engine: SkillEngine,
    skill: str,
    inputs: dict[str, Any],
    user: dict[str, Any] | None,
    version: str | None,
    run_id: str,
) -> Any:
    return engine.run(
        skill, inputs, user=user, version=version, run_id=run_id,
    )
