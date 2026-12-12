"""Phase 5.2 Trace API route tests (direct handler calls)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import Response

from src.api.routes import trace as trace_route
from src.core.model_gateway import Usage
from src.trace.context import trace_scope
from src.trace.repository import InMemoryTraceRepository
from src.trace.service import TraceService


def _user(
    *,
    department_id: str | None = None,
    is_superuser: bool = False,
) -> dict[str, Any]:
    return {
        "username": "tester",
        "department_id": department_id,
        "roles": ("employee",),
        "permissions": ["tasks:read", "tasks:write"],
        "is_superuser": is_superuser,
    }


def _usage(**overrides: Any) -> Usage:
    values: dict[str, Any] = {
        "task": "task-1",
        "model": "m1",
        "provider": "openai",
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "total_tokens": 150,
        "cost_usd": 0.002,
        "latency_ms": 10.0,
        "attempts": 1,
    }
    values.update(overrides)
    return Usage(**values)


def _service() -> TraceService:
    return TraceService(InMemoryTraceRepository())


def _patch(
    monkeypatch: pytest.MonkeyPatch, service: TraceService,
) -> None:
    monkeypatch.setattr(trace_route, "get_trace_service", lambda: service)


class TestDisabledTrace:
    def test_reads_return_empty_data(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service = TraceService(InMemoryTraceRepository(), enabled=False)
        _patch(monkeypatch, service)

        detail = trace_route.get_task_trace("missing", limit=500, user=_user())
        assert detail.enabled is False
        assert detail.events == []
        assert detail.costs.calls == 0

        response = Response()
        assert trace_route.list_model_calls(
            response,
            request_id=None, task=None, model=None,
            limit=200, offset=0, user=_user(),
        ) == []
        assert response.headers["X-Total-Count"] == "0"

        costs = trace_route.get_cost_summary(
            request_id=None, task=None, user=_user(),
        )
        assert costs.calls == 0


class TestEnabledTrace:
    def test_task_trace_combines_every_record_type(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        service = _service()
        with trace_scope(request_id="req-1", task="q", department_id="dep-1"):
            service.record_event("task_started", status="running")
            service.record_model_usage(_usage())
            service.record_tool_calls([{"tool": "sql", "ok": True}])
            service.record_event("task_finished", status="ok")
        _patch(monkeypatch, service)

        detail = trace_route.get_task_trace(
            "req-1", limit=500, user=_user(department_id="dep-1"),
        )
        assert detail.enabled is True
        assert [event.type for event in detail.events] == [
            "task_started", "task_finished",
        ]
        assert detail.model_calls[0].model == "m1"
        assert detail.model_calls[0].total_tokens == 150
        assert detail.tool_invocations[0].tool == "sql"
        assert detail.costs.calls == 1
        assert detail.costs.cost_usd == pytest.approx(0.002)

    def test_model_call_listing_and_total_header(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        service = _service()
        with trace_scope(request_id="req-2"):
            service.record_model_usage(_usage())
            service.record_model_usage(_usage(model="m2"))
        _patch(monkeypatch, service)

        response = Response()
        rows = trace_route.list_model_calls(
            response,
            request_id="req-2", task=None, model="m2",
            limit=200, offset=0, user=_user(),
        )
        assert [row.model for row in rows] == ["m2"]
        assert response.headers["X-Total-Count"] == "1"

    def test_tool_and_event_listing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service = _service()
        with trace_scope(request_id="req-3"):
            service.record_tool_calls(
                [
                    {"tool": "sql", "ok": True},
                    {"tool": "sql", "ok": False, "error": "bad"},
                ]
            )
            service.record_event("task_started")
        _patch(monkeypatch, service)

        response = Response()
        tools = trace_route.list_tool_invocations(
            response,
            request_id="req-3", task=None, tool="sql", ok=False,
            limit=200, offset=0, user=_user(),
        )
        assert len(tools) == 1
        assert tools[0].error == "bad"

        events = trace_route.list_task_events(
            response,
            request_id="req-3", task=None, type="task_started",
            limit=200, offset=0, user=_user(),
        )
        assert [event.type for event in events] == ["task_started"]

    def test_costs_endpoint_filters_by_task(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        service = _service()
        with trace_scope(request_id="req-4"):
            service.record_model_usage(_usage(task="weekly"))
            service.record_model_usage(_usage(task="other", cost_usd=0.5))
        _patch(monkeypatch, service)

        summary = trace_route.get_cost_summary(
            request_id=None, task="weekly", user=_user(),
        )
        assert summary.calls == 1
        assert summary.cost_usd == pytest.approx(0.002)

    def test_department_scope_hides_other_departments(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        service = _service()
        with trace_scope(request_id="req-5", department_id="dep-1"):
            service.record_model_usage(_usage())
        _patch(monkeypatch, service)

        rows = trace_route.list_model_calls(
            Response(),
            request_id="req-5", task=None, model=None,
            limit=200, offset=0, user=_user(department_id="dep-2"),
        )
        assert rows == []
        detail = trace_route.get_task_trace(
            "req-5", limit=500, user=_user(department_id="dep-2"),
        )
        assert detail.model_calls == []
        assert detail.costs.calls == 0
