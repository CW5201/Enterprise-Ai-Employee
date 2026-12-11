"""Phase 4.2 workflow API route tests (direct calls + app wiring)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import HTTPException

from src.api.routes import workflows as wf_route
from src.core.config_loader import WorkflowSettings
from tests.unit.test_workflows import _harness


class _Settings:
    def __init__(self, *, enabled: bool) -> None:
        self.workflows = WorkflowSettings(enabled=enabled)


def _patch(
    monkeypatch: pytest.MonkeyPatch,
    runner: Any,
    *,
    enabled: bool = True,
) -> None:
    monkeypatch.setattr(wf_route, "get_runner", lambda: runner)
    monkeypatch.setattr(wf_route, "get_settings", lambda: _Settings(enabled=enabled))


def _user(
    *,
    username: str = "boss",
    department_id: str | None = None,
) -> dict[str, Any]:
    return {
        "username": username,
        "department_id": department_id,
        "roles": ("employee",),
        "permissions": ["tasks:read", "tasks:write"],
        "is_superuser": False,
    }


def _body(**inputs: Any) -> wf_route.WorkflowStartRequest:
    return wf_route.WorkflowStartRequest(inputs=inputs)


def _list_workflows() -> list[wf_route.WorkflowOut]:
    return wf_route.list_workflows(user=_user())


def _list_runs(**kwargs: Any) -> list[wf_route.WorkflowRunOut]:
    params: dict[str, Any] = {
        "status_filter": None,
        "workflow_key": None,
        "limit": 100,
        "offset": 0,
        "user": _user(),
    }
    params.update(kwargs)
    return wf_route.list_runs(**params)


class TestWorkflowApiReads:
    def test_disabled_returns_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner, enabled=False)
        assert _list_workflows() == []
        assert _list_runs() == []

    def test_list_definitions(self, monkeypatch: pytest.MonkeyPatch) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner)
        listed = _list_workflows()
        assert [w.key for w in listed] == ["demo_flow"]
        assert listed[0].steps[0].skill == "demo_flow_skill"

    async def test_missing_workflow_is_404(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner)
        with pytest.raises(HTTPException) as exc:
            await wf_route.start_run("missing", _body(text="x"), None, user=_user())
        assert exc.value.status_code == 404


class TestWorkflowApiLifecycle:
    async def test_start_get_events_and_cancel(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner)

        run = await wf_route.start_run(
            "demo_flow", _body(text="hello", send=True), None, user=_user(username="alice"),
        )
        assert run.status == "waiting_approval"
        assert run.current_step == "notify"

        detail = wf_route.get_run(run.id, user=_user())
        assert detail.id == run.id

        events = wf_route.list_events(run.id, 500, 0, user=_user())
        assert "approval_required" in [e.type for e in events]

        listed = _list_runs()
        assert [r.id for r in listed] == [run.id]

        cancelled = wf_route.cancel_run(run.id, user=_user())
        assert cancelled.status == "cancelled"

    async def test_resume_after_approval(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner, recorder, queue, _ = _harness()
        _patch(monkeypatch, runner)

        run = await wf_route.start_run(
            "demo_flow", _body(text="hello", send=True), None, user=_user(username="alice"),
        )
        approval = queue.list(status="pending")[0]
        queue.decide(approval["id"], status="approved", decided_by="boss")

        resumed = await wf_route.resume_run(run.id, user=_user())
        assert resumed.status == "succeeded"
        assert len(recorder.by_capability("demo.send")) == 1

    async def test_resume_terminal_run_is_409(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner)
        run = await wf_route.start_run(
            "demo_flow", _body(text="hello", send=False), None, user=_user(username="alice"),
        )
        assert run.status == "succeeded"
        with pytest.raises(HTTPException) as exc:
            await wf_route.resume_run(run.id, user=_user())
        assert exc.value.status_code == 409

    async def test_retry_non_terminal_is_409(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner)
        run = await wf_route.start_run(
            "demo_flow", _body(text="hello", send=True), None, user=_user(username="alice"),
        )
        with pytest.raises(HTTPException) as exc:
            await wf_route.retry_run(run.id, user=_user())
        assert exc.value.status_code == 409

    async def test_disabled_start_is_503(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner, enabled=False)
        with pytest.raises(HTTPException) as exc:
            await wf_route.start_run(
                "demo_flow", _body(text="x"), None, user=_user(),
            )
        assert exc.value.status_code == 503


class _FakeRequest:
    async def is_disconnected(self) -> bool:
        return False


class TestWorkflowEventStream:
    async def test_replays_events_and_finishes(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner)
        run = await runner.start(
            runner.registry.get("demo_flow"),
            {"text": "hello", "send": False},
            user=_user(username="alice"),
        )
        response = await wf_route.stream_run_events(
            run["id"], _FakeRequest(), poll_seconds=0.1, user=_user(),
        )
        frames = [chunk async for chunk in response.body_iterator]
        payloads = [json.loads(frame[len("data: "):].strip()) for frame in frames]

        event_types = [
            p["event"]["type"]
            for p in payloads
            if p["type"] == "workflow_event"
        ]
        assert "run_started" in event_types
        assert "step_succeeded" in event_types
        assert payloads[-1]["type"] == "run_finished"
        assert payloads[-1]["run"]["status"] == "succeeded"

    async def test_disabled_stream_is_503(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner, enabled=False)
        with pytest.raises(HTTPException) as exc:
            await wf_route.stream_run_events(
                "any", _FakeRequest(), poll_seconds=0.1, user=_user(),
            )
        assert exc.value.status_code == 503


class TestWorkflowApiIsolation:
    async def test_department_scope(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner)
        run = await runner.start(
            runner.registry.get("demo_flow"),
            {"text": "hello", "send": False},
            user={"username": "alice", "department_id": "d1"},
        )

        with pytest.raises(HTTPException) as exc:
            wf_route.get_run(run["id"], user=_user(department_id="d2"))
        assert exc.value.status_code == 403

        scoped = _list_runs(user=_user(department_id="d2"))
        assert scoped == []
        own = _list_runs(user=_user(department_id="d1"))
        assert [r.id for r in own] == [run["id"]]

    def test_missing_run_is_404(self, monkeypatch: pytest.MonkeyPatch) -> None:
        runner, _, _, _ = _harness()
        _patch(monkeypatch, runner)
        with pytest.raises(HTTPException) as exc:
            wf_route.get_run("missing", user=_user())
        assert exc.value.status_code == 404


def test_app_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
    monkeypatch.setenv("EAE_AUTH_MODE", "off")
    import src.api.main as main_module

    monkeypatch.setattr(main_module, "_create_employee", lambda: object())
    with TestClient(main_module.create_app()) as client:
        response = client.get("/api/workflows")
        assert response.status_code == 200
        assert response.json() == []
