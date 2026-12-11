"""Phase 4.2 workflow runner / interrupt-resume unit tests."""

from __future__ import annotations

from typing import Any

import pytest

from src.core.config_loader import SkillSettings, WorkflowSettings
from src.db.repositories.approval_repository import InMemoryApprovalRepository
from src.skills import (
    CallableCapabilityProvider,
    CapabilityRegistry,
    SkillDefinition,
    SkillEngine,
    SkillRegistry,
    SkillStep,
)
from src.skills.approval_queue import ApprovalQueue, QueueApprovalGate
from src.workflows.errors import (
    WorkflowConflictError,
    WorkflowNotFoundError,
    WorkflowResumeError,
    WorkflowValidationError,
)
from src.workflows.models import (
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowStep,
    resolve_references,
)
from src.workflows.runner import WorkflowRunner
from src.workflows.store import InMemoryWorkflowRepository

# -- fixtures / helpers ------------------------------------------------------


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def installed(self, name: str):
        def _provider(**kwargs: Any) -> dict[str, Any]:
            self.calls.append({"capability": name, **kwargs})
            return {"ok": True, "capability": name}

        return CallableCapabilityProvider(_provider)

    def send(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"capability": "demo.send", **kwargs})
        return {"sent": True}

    def by_capability(self, capability: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if c["capability"] == capability]


def _skill(
    *,
    high_risk_steps: int = 1,
    conditional: bool = True,
) -> SkillDefinition:
    steps = [
        SkillStep(
            id="prepare",
            capability="demo.prepare",
            input={"text": {"$input": "text"}},
        )
    ]
    for index in range(high_risk_steps):
        step_id = "send" if high_risk_steps == 1 else f"send_{index}"
        kwargs: dict[str, Any] = {
            "id": step_id,
            "capability": "demo.send",
            "risk_level": "high",
            "input": {"text": {"$step": "prepare", "path": "text"}},
        }
        if conditional:
            kwargs["when"] = {"$input": "send", "default": False}
        steps.append(SkillStep(**kwargs))
    return SkillDefinition(
        name="demo_flow_skill",
        version="1.0.0",
        status="published",
        input_schema={
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "send": {"type": "boolean", "default": False},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        steps=steps,
    )


def _harness(
    *,
    skill: SkillDefinition | None = None,
    four_eyes: bool = True,
) -> tuple[WorkflowRunner, _Recorder, ApprovalQueue, InMemoryWorkflowRepository]:
    recorder = _Recorder()
    capabilities = CapabilityRegistry()
    capabilities.register(
        "demo.prepare",
        CallableCapabilityProvider(
            lambda **kw: {"text": str(kw.get("text", "")).upper()},
        ),
    )
    capabilities.register("demo.send", CallableCapabilityProvider(recorder.send))

    registry = SkillRegistry()
    registry.register(skill or _skill())
    queue = ApprovalQueue(
        InMemoryApprovalRepository(), four_eyes=four_eyes, expiry_seconds=3600,
    )
    engine = SkillEngine(
        registry,
        capabilities,
        SkillSettings(enabled=True, audit_limit=100),
        approval_gate=QueueApprovalGate(queue),
    )
    workflows = WorkflowRegistry()
    workflows.register(
        WorkflowDefinition(
            key="demo_flow",
            name="Demo Flow",
            steps=[
                WorkflowStep(
                    id="notify",
                    skill="demo_flow_skill",
                    inputs={
                        "text": {"$input": "text"},
                        "send": {"$input": "send", "default": False},
                    },
                )
            ],
        )
    )
    store = InMemoryWorkflowRepository()
    runner = WorkflowRunner(
        store,
        workflows,
        engine,
        queue,
        WorkflowSettings(enabled=True),
    )
    return runner, recorder, queue, store


# -- definition / resolver ---------------------------------------------------


class TestDefinition:
    def test_duplicate_step_ids_rejected(self) -> None:
        with pytest.raises(WorkflowValidationError):
            WorkflowDefinition(
                key="bad",
                name="Bad",
                steps=[
                    WorkflowStep(id="a", skill="x"),
                    WorkflowStep(id="a", skill="y"),
                ],
            )

    def test_registry_versions(self) -> None:
        registry = WorkflowRegistry()
        registry.register(WorkflowDefinition(key="w", name="v1", version=1, steps=[WorkflowStep(id="a", skill="s")]))
        registry.register(WorkflowDefinition(key="w", name="v2", version=2, steps=[WorkflowStep(id="a", skill="s")]))
        assert registry.get("w").version == 2
        assert registry.get("w", 1).version == 1
        with pytest.raises(WorkflowNotFoundError):
            registry.get("missing")

    def test_resolve_references(self) -> None:
        results = {"s1": {"output": {"value": {"nested": 7}}, "status": "succeeded"}}
        resolved = resolve_references(
            {
                "a": {"$input": "x"},
                "b": {"$step": "s1", "path": "value.nested"},
                "c": {"$input": "missing", "default": 3},
            },
            {"x": 1},
            results,
        )
        assert resolved == {"a": 1, "b": 7, "c": 3}

    def test_resolve_missing_input_raises(self) -> None:
        with pytest.raises(WorkflowValidationError):
            resolve_references({"$input": "nope"}, {}, {})


# -- runner ------------------------------------------------------------------


class TestRunnerPauseResume:
    async def test_start_pauses_before_any_execution(self) -> None:
        runner, recorder, queue, _ = _harness()
        run = await runner.start(
            runner.registry.get("demo_flow"),
            {"text": "hello", "send": True},
            user={"username": "alice"},
        )
        assert run["status"] == "waiting_approval"
        assert run["current_step"] == "notify"
        # Nothing ran: not even the low-risk prepare step.
        assert recorder.calls == []
        pending = queue.list(status="pending")
        assert len(pending) == 1
        assert pending[0]["step_id"] == "send"

        types = [e["type"] for e in runner.events(run["id"])]
        assert "run_started" in types
        assert "approval_required" in types
        assert "run_waiting_approval" in types

    async def test_resume_after_approval_executes_once(self) -> None:
        runner, recorder, queue, _ = _harness()
        run = await runner.start(
            runner.registry.get("demo_flow"),
            {"text": "hello", "send": True},
            user={"username": "alice"},
        )
        approval = queue.list(status="pending")[0]
        queue.decide(approval["id"], status="approved", decided_by="boss")

        resumed = await runner.resume(run["id"], user={"username": "boss"})
        assert resumed["status"] == "succeeded"
        assert len(recorder.by_capability("demo.send")) == 1
        assert resumed["results"]["notify"]["status"] == "succeeded"

        types = [e["type"] for e in runner.events(run["id"])]
        assert "run_resumed" in types
        assert "step_succeeded" in types
        assert "run_succeeded" in types

    async def test_rejected_approval_fails_without_execution(self) -> None:
        runner, recorder, queue, _ = _harness()
        run = await runner.start(
            runner.registry.get("demo_flow"),
            {"text": "hello", "send": True},
            user={"username": "alice"},
        )
        approval = queue.list(status="pending")[0]
        queue.decide(approval["id"], status="rejected", decided_by="boss")

        resumed = await runner.resume(run["id"], user={"username": "boss"})
        assert resumed["status"] == "failed"
        assert recorder.by_capability("demo.send") == []
        assert "rejected" in (resumed["error"] or "")

    async def test_no_high_risk_runs_directly(self) -> None:
        runner, recorder, queue, _ = _harness()
        run = await runner.start(
            runner.registry.get("demo_flow"),
            {"text": "hello", "send": False},
            user={"username": "alice"},
        )
        assert run["status"] == "succeeded"
        assert queue.list(status="pending") == []
        assert recorder.by_capability("demo.send") == []

    async def test_two_high_risk_steps_need_both_approvals(self) -> None:
        runner, recorder, queue, _ = _harness(skill=_skill(high_risk_steps=2))
        run = await runner.start(
            runner.registry.get("demo_flow"),
            {"text": "hello", "send": True},
            user={"username": "alice"},
        )
        assert run["status"] == "waiting_approval"
        pending = queue.list(status="pending")
        assert len(pending) == 2

        # Approve only one: the run must stay paused and execute nothing.
        queue.decide(pending[0]["id"], status="approved", decided_by="boss")
        still = await runner.resume(run["id"], user={"username": "boss"})
        assert still["status"] == "waiting_approval"
        assert recorder.calls == []

        queue.decide(pending[1]["id"], status="approved", decided_by="boss")
        done = await runner.resume(run["id"], user={"username": "boss"})
        assert done["status"] == "succeeded"
        # Exactly one send per high-risk step, no duplicates from re-running.
        assert len(recorder.by_capability("demo.send")) == 2


class TestRunnerIdempotencyAndTransitions:
    async def test_idempotency_key_prevents_second_run(self) -> None:
        runner, _, _, store = _harness()
        definition = runner.registry.get("demo_flow")
        first = await runner.start(
            definition,
            {"text": "a", "send": True},
            user={"username": "alice"},
            idempotency_key="same-key",
        )
        second = await runner.start(
            definition,
            {"text": "a", "send": True},
            user={"username": "alice"},
            idempotency_key="same-key",
        )
        assert first["id"] == second["id"]
        assert store.count_runs() == 1

    async def test_cancel_waiting_run(self) -> None:
        runner, _, _, _ = _harness()
        run = await runner.start(
            runner.registry.get("demo_flow"),
            {"text": "a", "send": True},
        )
        cancelled = runner.cancel(run["id"])
        assert cancelled["status"] == "cancelled"
        with pytest.raises(WorkflowConflictError):
            await runner.resume(run["id"])

    async def test_retry_clones_failed_run(self) -> None:
        runner, _, queue, store = _harness()
        run = await runner.start(
            runner.registry.get("demo_flow"),
            {"text": "a", "send": True},
        )
        approval = queue.list(status="pending")[0]
        queue.decide(approval["id"], status="rejected", decided_by="boss")
        failed = await runner.resume(run["id"])
        assert failed["status"] == "failed"

        retried = await runner.retry(run["id"])
        assert retried["id"] != run["id"]
        assert retried["retry_of"] == run["id"]
        assert store.count_runs() == 2

    async def test_resume_without_checkpoint_errors(self) -> None:
        runner, _, _, store = _harness()
        # Simulate a run row that exists but has no LangGraph checkpoint.
        store.create_run(
            {
                "id": "orphan",
                "workflow_key": "demo_flow",
                "workflow_name": "Demo Flow",
                "definition_version": 1,
                "status": "waiting_approval",
                "thread_id": "orphan",
                "inputs": {"text": "a", "send": True},
                "results": {},
                "created_at": "2026-12-11T00:00:00Z",
                "updated_at": "2026-12-11T00:00:00Z",
            }
        )
        with pytest.raises(WorkflowResumeError):
            await runner.resume("orphan")
