"""Phase 4.1 approval queue + gate + API unit tests."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import HTTPException

from src.core.config_loader import SkillSettings
from src.db.repositories.approval_repository import InMemoryApprovalRepository
from src.skills import (
    CallableCapabilityProvider,
    CapabilityRegistry,
    SkillDefinition,
    SkillEngine,
    SkillRegistry,
    SkillStep,
)
from src.skills.approval_queue import (
    ApprovalConflictError,
    ApprovalExpiredError,
    ApprovalNotFoundError,
    ApprovalQueue,
    QueueApprovalGate,
)


def _skill(*, steps: list[SkillStep] | None = None) -> SkillDefinition:
    return SkillDefinition(
        name="approval_demo",
        version="1.0.0",
        description="approval demo",
        status="published",
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        steps=steps
        or [
            SkillStep(
                id="send",
                capability="email.send",
                risk_level="high",
                input={"text": {"$input": "text"}},
            )
        ],
    )


def _queue(
    *,
    four_eyes: bool = True,
    expiry_seconds: int = 3600,
    now: list[float] | None = None,
) -> ApprovalQueue:
    clock = (lambda: now[0]) if now is not None else None
    kwargs: dict[str, Any] = {"four_eyes": four_eyes, "expiry_seconds": expiry_seconds}
    if clock is not None:
        kwargs["clock"] = clock
    return ApprovalQueue(InMemoryApprovalRepository(), **kwargs)


def _engine(
    *,
    queue: ApprovalQueue,
    capabilities: CapabilityRegistry | None = None,
) -> SkillEngine:
    registry = SkillRegistry()
    registry.register(_skill())
    return SkillEngine(
        registry,
        capabilities or CapabilityRegistry(),
        SkillSettings(enabled=True, audit_limit=50),
        approval_gate=QueueApprovalGate(queue),
    )


def _recorder() -> tuple[list[dict[str, Any]], CallableCapabilityProvider]:
    calls: list[dict[str, Any]] = []

    def _send(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"sent": True}

    return calls, CallableCapabilityProvider(_send)


class TestQueueLifecycle:
    def test_request_is_pending_and_idempotent(self) -> None:
        queue = _queue()
        skill = _skill()
        record = queue.request(
            run_id="run-1",
            skill=skill,
            step=skill.steps[0],
            inputs={"text": "hello", "password": "secret"},
            user={"username": "alice", "department_id": "d1"},
        )
        assert record["status"] == "pending"
        assert record["requested_by"] == "alice"
        assert record["department_id"] == "d1"
        assert record["payload"]["inputs"]["password"] == "***"
        assert record["expires_at"]

        again = queue.request(
            run_id="run-1",
            skill=skill,
            step=skill.steps[0],
            inputs={"text": "hello"},
            user={"username": "alice"},
        )
        assert again["id"] == record["id"]
        assert queue.count(status="pending") == 1

    def test_approve_and_reject(self) -> None:
        queue = _queue()
        skill = _skill()
        record = queue.request(
            run_id="run-1",
            skill=skill,
            step=skill.steps[0],
            inputs={"text": "x"},
            user={"username": "alice"},
        )
        approved = queue.decide(
            record["id"], status="approved", decided_by="boss", comment="lgtm",
        )
        assert approved["status"] == "approved"
        assert approved["decided_by"] == "boss"
        assert approved["comment"] == "lgtm"

        with pytest.raises(ApprovalConflictError):
            queue.decide(record["id"], status="rejected", decided_by="boss")

        with pytest.raises(ApprovalNotFoundError):
            queue.get("missing")

    def test_four_eyes_blocks_self_approval(self) -> None:
        queue = _queue(four_eyes=True)
        skill = _skill()
        record = queue.request(
            run_id="run-1",
            skill=skill,
            step=skill.steps[0],
            inputs={"text": "x"},
            user={"username": "alice"},
        )
        with pytest.raises(ApprovalConflictError):
            queue.decide(record["id"], status="approved", decided_by="alice")
        # Another approver can still decide it.
        assert queue.decide(
            record["id"], status="approved", decided_by="boss",
        )["status"] == "approved"

    def test_four_eyes_can_be_disabled(self) -> None:
        queue = _queue(four_eyes=False)
        skill = _skill()
        record = queue.request(
            run_id="run-1",
            skill=skill,
            step=skill.steps[0],
            inputs={"text": "x"},
            user={"username": "alice"},
        )
        assert queue.decide(
            record["id"], status="approved", decided_by="alice",
        )["status"] == "approved"

    def test_expiry_sweep_blocks_late_decision(self) -> None:
        now = [1_000_000.0]
        queue = _queue(expiry_seconds=10, now=now)
        skill = _skill()
        record = queue.request(
            run_id="run-1",
            skill=skill,
            step=skill.steps[0],
            inputs={"text": "x"},
        )
        now[0] += 11
        assert queue.is_expired(record) is True
        with pytest.raises(ApprovalExpiredError):
            queue.decide(record["id"], status="approved", decided_by="boss")
        assert queue.get(record["id"])["status"] == "expired"
        with pytest.raises(ApprovalConflictError):
            queue.decide(record["id"], status="approved", decided_by="boss")

    def test_list_filters_and_department_scope(self) -> None:
        queue = _queue()
        skill = _skill()
        first = queue.request(
            run_id="run-1",
            skill=skill,
            step=skill.steps[0],
            inputs={"text": "a"},
            user={"username": "alice", "department_id": "d1"},
        )
        queue.request(
            run_id="run-2",
            skill=skill,
            step=skill.steps[0],
            inputs={"text": "b"},
            user={"username": "bob", "department_id": "d2"},
        )
        assert len(queue.list()) == 2
        assert len(queue.list(run_id="run-1")) == 1
        assert len(
            queue.list(department_id="d1", department_scoped=True),
        ) == 1
        queue.decide(first["id"], status="approved", decided_by="boss")
        assert len(queue.list(status="approved")) == 1


class TestQueueGate:
    def test_first_check_queues_and_blocks(self) -> None:
        queue = _queue()
        calls, provider = _recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("email.send", provider)
        engine = _engine(queue=queue, capabilities=capabilities)

        result = engine.run(
            "approval_demo", {"text": "hello"}, user={"username": "alice"},
        )
        assert result.status == "approval_required"
        assert result.approval_required is True
        assert calls == []
        assert len(queue.list(status="pending")) == 1

    def test_approved_request_executes_on_resume(self) -> None:
        queue = _queue()
        calls, provider = _recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("email.send", provider)
        engine = _engine(queue=queue, capabilities=capabilities)

        first = engine.run(
            "approval_demo", {"text": "hello"}, user={"username": "alice"},
        )
        assert first.status == "approval_required"
        pending = queue.list(status="pending")[0]
        queue.decide(pending["id"], status="approved", decided_by="boss")

        resumed = engine.run(
            "approval_demo",
            {"text": "hello"},
            user={"username": "alice"},
            run_id=first.run_id,
        )
        assert resumed.status == "succeeded"
        assert resumed.ok is True
        assert len(calls) == 1
        assert calls[0]["text"] == "hello"
        assert resumed.steps[0].approval["approved"] is True

    def test_rejected_request_stays_blocked(self) -> None:
        queue = _queue()
        calls, provider = _recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("email.send", provider)
        engine = _engine(queue=queue, capabilities=capabilities)

        first = engine.run(
            "approval_demo", {"text": "hello"}, user={"username": "alice"},
        )
        pending = queue.list(status="pending")[0]
        queue.decide(pending["id"], status="rejected", decided_by="boss")

        resumed = engine.run(
            "approval_demo",
            {"text": "hello"},
            user={"username": "alice"},
            run_id=first.run_id,
        )
        assert resumed.status == "approval_required"
        assert calls == []
        assert "rejected" in (resumed.steps[0].approval or {}).get("reason", "")

    def test_two_high_risk_steps_queue_separately(self) -> None:
        registry = SkillRegistry()
        registry.register(
            _skill(
                steps=[
                    SkillStep(id="send-1", capability="email.send", risk_level="high"),
                    SkillStep(id="send-2", capability="email.send", risk_level="high"),
                ],
            )
        )
        calls, provider = _recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("email.send", provider)
        queue = _queue()
        engine = SkillEngine(
            registry,
            capabilities,
            SkillSettings(enabled=True, audit_limit=50),
            approval_gate=QueueApprovalGate(queue),
        )
        result = engine.run("approval_demo", {"text": "hello"})
        assert result.status == "approval_required"
        assert len(queue.list(status="pending")) == 1
        assert calls == []

        pending = queue.list(status="pending")[0]
        queue.decide(pending["id"], status="approved", decided_by="boss")
        resumed = engine.run(
            "approval_demo", {"text": "hello"}, run_id=result.run_id,
        )
        assert resumed.status == "approval_required"
        assert len(calls) == 1
        assert calls[0].get("step") != "send-2"
        assert len(queue.list(status="pending")) == 1


class TestApprovalApi:
    def _patch(self, monkeypatch: pytest.MonkeyPatch, queue: ApprovalQueue) -> None:
        from src.api.routes import approvals as approvals_route

        monkeypatch.setattr(approvals_route, "get_queue", lambda: queue)

    def _user(
        self,
        *,
        username: str = "boss",
        department_id: str | None = None,
        permissions: tuple[str, ...] = ("tasks:read", "tasks:write"),
    ) -> dict[str, Any]:
        return {
            "username": username,
            "department_id": department_id,
            "roles": ("employee",),
            "permissions": list(permissions),
            "is_superuser": False,
        }

    def _record(self, queue: ApprovalQueue, **user: Any) -> dict[str, Any]:
        skill = _skill()
        return queue.request(
            run_id="run-1",
            skill=skill,
            step=skill.steps[0],
            inputs={"text": "x"},
            user=user or {"username": "alice"},
        )

    def test_list_get_and_decide(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import approvals as approvals_route

        queue = _queue()
        self._patch(monkeypatch, queue)
        record = self._record(queue, username="alice")

        listed = approvals_route.list_approvals(
            status_filter=None,
            run_id=None,
            skill=None,
            limit=50,
            offset=0,
            user=self._user(),
        )
        assert len(listed) == 1

        detail = approvals_route.get_approval(record["id"], user=self._user())
        assert detail.status == "pending"
        assert detail.payload["inputs"]["text"] == "x"

        approved = approvals_route.approve_approval(
            record["id"],
            approvals_route.ApprovalDecisionBody(comment="ok"),
            user=self._user(),
        )
        assert approved.status == "approved"
        assert approved.decided_by == "boss"

    def test_errors_map_to_http(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import approvals as approvals_route

        queue = _queue()
        self._patch(monkeypatch, queue)
        record = self._record(queue, username="alice")

        with pytest.raises(HTTPException) as missing:
            approvals_route.get_approval("missing", user=self._user())
        assert missing.value.status_code == 404

        # Four-eyes: alice requested it, so alice cannot approve it.
        with pytest.raises(HTTPException) as conflict:
            approvals_route.approve_approval(
                record["id"],
                None,
                user=self._user(username="alice"),
            )
        assert conflict.value.status_code == 409

        approvals_route.approve_approval(record["id"], None, user=self._user())
        with pytest.raises(HTTPException) as again:
            approvals_route.reject_approval(record["id"], None, user=self._user())
        assert again.value.status_code == 409

    def test_department_scope(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import approvals as approvals_route

        queue = _queue()
        self._patch(monkeypatch, queue)
        record = self._record(
            queue, username="alice", department_id="d1",
        )

        with pytest.raises(HTTPException) as denied:
            approvals_route.get_approval(
                record["id"],
                user=self._user(department_id="d2"),
            )
        assert denied.value.status_code == 403

        listed = approvals_route.list_approvals(
            status_filter=None,
            run_id=None,
            skill=None,
            limit=50,
            offset=0,
            user=self._user(department_id="d2"),
        )
        assert listed == []

    def test_app_wiring(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from fastapi.testclient import TestClient

        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EAE_AUTH_MODE", "off")
        import src.api.main as main_module

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        with TestClient(main_module.create_app()) as client:
            response = client.get("/api/approvals")
            assert response.status_code == 200
            assert response.json() == []
