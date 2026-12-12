"""Phase 5.2 trace service / persistence unit tests.

Everything here uses the in-memory repository; the durable PostgreSQL path is
covered by ``tests/integration/test_trace_persistence.py``.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.core.llm_client import LLMClient
from src.core.model_gateway import ModelGateway, ModelSpec, Usage, UsageLedger
from src.core.observability import observe
from src.trace.context import get_trace_context, trace_scope
from src.trace.integration import attach_usage_sink, estimated_usage
from src.trace.repository import InMemoryTraceRepository
from src.trace.runtime import get_trace_service, reset_trace_runtime
from src.trace.service import TraceService


def _service(max_records: int = 5000) -> TraceService:
    return TraceService(InMemoryTraceRepository(max_records=max_records))


def _usage(**overrides: Any) -> Usage:
    values: dict[str, Any] = {
        "task": "task-1",
        "model": "m1",
        "provider": "openai",
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "total_tokens": 150,
        "cost_usd": 0.002,
        "latency_ms": 12.5,
        "attempts": 1,
        "node": "answer",
    }
    values.update(overrides)
    return Usage(**values)


class TestRecordModelUsage:
    def test_records_usage_and_cost(self) -> None:
        service = _service()
        with trace_scope(request_id="req-1", task="weekly", department_id="dep-1"):
            record = service.record_model_usage(_usage())

        assert record is not None
        assert record["request_id"] == "req-1"
        assert record["department_id"] == "dep-1"
        assert record["task"] == "task-1"
        assert record["node"] == "answer"
        assert record["prompt_tokens"] == 100

        rows = service.list_model_calls(request_id="req-1")
        assert len(rows) == 1
        assert rows[0]["model"] == "m1"
        summary = service.cost_summary(request_id="req-1")
        assert summary["calls"] == 1
        assert summary["total_tokens"] == 150
        assert summary["cost_usd"] == pytest.approx(0.002)

    def test_usage_without_task_uses_context_task(self) -> None:
        service = _service()
        with trace_scope(request_id="req-2", task="context-task"):
            service.record_model_usage(_usage(task=None))
        row = service.list_model_calls(request_id="req-2")[0]
        assert row["task"] == "context-task"

    def test_cost_summary_groups_by_model(self) -> None:
        service = _service()
        with trace_scope(request_id="req-3"):
            service.record_model_usage(_usage(model="a", cost_usd=0.001))
            service.record_model_usage(
                _usage(model="b", total_tokens=20, cost_usd=0.0005),
            )
            service.record_model_usage(_usage(model="a", cost_usd=0.002))

        summary = service.cost_summary(request_id="req-3")
        assert summary["calls"] == 3
        assert summary["cost_usd"] == pytest.approx(0.0035)
        assert summary["by_model"]["a"]["calls"] == 2
        assert summary["by_model"]["a"]["cost_usd"] == pytest.approx(0.003)
        assert summary["by_model"]["b"]["calls"] == 1


class TestRecordToolCallsAndEvents:
    def test_tool_calls_are_filterable(self) -> None:
        service = _service()
        rows = [
            {"tool": "sql", "ok": True, "duration_ms": 3.0, "audit_id": "a1"},
            {"tool": "rag", "ok": False, "error": "boom", "audit_id": "a2"},
        ]
        with trace_scope(request_id="req-t", task="q", department_id="dep-1"):
            count = service.record_tool_calls(rows)
        assert count == 2

        assert len(service.list_tool_invocations(request_id="req-t")) == 2
        failed = service.list_tool_invocations(request_id="req-t", ok=False)
        assert [row["tool"] for row in failed] == ["rag"]
        assert failed[0]["error"] == "boom"
        assert service.count_tool_invocations(request_id="req-t", tool="sql") == 1

    def test_explicit_request_and_department_override_context(self) -> None:
        service = _service()
        service.record_tool_calls(
            [{"tool": "sql", "ok": True}],
            request_id="explicit",
            task="question",
            department_id="dep-2",
        )
        row = service.list_tool_invocations(request_id="explicit")[0]
        assert row["department_id"] == "dep-2"
        assert row["task"] == "question"

    def test_events_are_chronological_in_task_trace(self) -> None:
        service = _service()
        with trace_scope(request_id="req-e", task="q"):
            service.record_event("task_started", status="running")
            service.record_event("task_finished", status="ok", data={"total_ms": 5})
        with trace_scope(request_id="req-e"):
            service.record_model_usage(_usage())
            service.record_tool_calls([{"tool": "sql", "ok": True}])

        trace = service.task_trace("req-e")
        assert trace["enabled"] is True
        assert [e["type"] for e in trace["events"]] == [
            "task_started", "task_finished",
        ]
        assert trace["events"][1]["data"]["total_ms"] == 5
        assert len(trace["model_calls"]) == 1
        assert len(trace["tool_invocations"]) == 1
        assert trace["costs"]["calls"] == 1

    def test_disabled_service_is_a_no_op(self) -> None:
        service = TraceService(InMemoryTraceRepository(), enabled=False)
        with trace_scope(request_id="req-x"):
            assert service.record_model_usage(_usage()) is None
            assert service.record_tool_calls([{"tool": "sql"}]) == 0
            assert service.record_event("task_started") is None
        assert service.list_model_calls() == []
        assert service.list_task_events() == []
        trace = service.task_trace("req-x")
        assert trace["enabled"] is False
        assert trace["events"] == []


class TestDepartmentScope:
    def test_scoped_queries_only_return_matching_department(self) -> None:
        service = _service()
        with trace_scope(request_id="r1", department_id="dep-1"):
            service.record_model_usage(_usage())
        with trace_scope(request_id="r2", department_id="dep-2"):
            service.record_model_usage(_usage())

        scoped = service.list_model_calls(
            department_id="dep-1", department_scoped=True,
        )
        assert [row["request_id"] for row in scoped] == ["r1"]
        assert service.cost_summary(
            department_id="dep-1", department_scoped=True,
        )["calls"] == 1

    def test_scoped_trace_hides_other_departments(self) -> None:
        service = _service()
        with trace_scope(request_id="r1", department_id="dep-1"):
            service.record_event("task_started")
        trace = service.task_trace(
            "r1", department_id="dep-2", department_scoped=True,
        )
        assert trace["events"] == []


class TestCapacity:
    def test_in_memory_repository_is_capped(self) -> None:
        service = _service(max_records=2)
        with trace_scope(request_id="cap"):
            for _ in range(5):
                service.record_model_usage(_usage())
        rows = service.list_model_calls(request_id="cap")
        assert len(rows) == 2


class TestLedgerAndClientIntegration:
    def test_usage_ledger_invokes_sink(self) -> None:
        seen: list[Usage] = []
        ledger = UsageLedger(sink=seen.append)
        ledger.record(_usage())
        assert len(seen) == 1
        assert ledger.totals()["calls"] == 1

    def test_failing_sink_does_not_break_recording(self) -> None:
        def broken(_usage: Usage) -> None:
            raise RuntimeError("sink down")

        ledger = UsageLedger(sink=broken)
        ledger.record(_usage())
        assert ledger.totals()["calls"] == 1

    def test_gateway_sink_persists_calls(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TRACE_ENABLED", "1")
        monkeypatch.setenv("TRACE_STORE", "memory")
        reset_trace_runtime()
        try:
            gateway = ModelGateway(
                [ModelSpec(name="offline", provider="offline")],
                routes={"default": ["offline"]},
            )
            attach_usage_sink(gateway)
            client = LLMClient(gateway=gateway)
            with trace_scope(request_id="req-g", task="t"):
                assert client.generate("system", "hello")
            rows = get_trace_service().list_model_calls(request_id="req-g")
            assert len(rows) == 1
            assert rows[0]["model"] == "offline"
            assert rows[0]["estimated_tokens"] is True
        finally:
            reset_trace_runtime()

    def test_legacy_backend_emits_estimated_usage(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TRACE_ENABLED", "1")
        monkeypatch.setenv("TRACE_STORE", "memory")
        reset_trace_runtime()
        try:
            from src.core.llm_client import _OfflineBackend

            client = LLMClient(backend=_OfflineBackend())
            with trace_scope(request_id="req-l", task="legacy"):
                client.generate("system", "hello")
            rows = get_trace_service().list_model_calls(request_id="req-l")
            assert len(rows) == 1
            assert rows[0]["estimated_tokens"] is True
            assert rows[0]["task"] == "legacy"
        finally:
            reset_trace_runtime()

    def test_runtime_returns_disabled_service_by_default(self) -> None:
        service = get_trace_service()
        assert service.enabled is False

    def test_estimated_usage_marks_tokens_as_estimated(self) -> None:
        usage = estimated_usage(
            system="a" * 40,
            user="b" * 40,
            output="c" * 40,
            model="legacy",
            provider="qwen",
            latency_ms=1.0,
        )
        assert usage.estimated_tokens is True
        assert usage.total_tokens == (
            usage.prompt_tokens + usage.completion_tokens
        )

    def test_observe_records_stage_event(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TRACE_ENABLED", "1")
        monkeypatch.setenv("TRACE_STORE", "memory")
        reset_trace_runtime()
        try:
            with trace_scope(request_id="req-stage", task="q"), observe("intent"):
                pass
            events = get_trace_service().list_task_events(request_id="req-stage")
            assert [event["type"] for event in events] == ["stage"]
            assert events[0]["node"] == "intent"
            assert events[0]["status"] == "ok"
        finally:
            reset_trace_runtime()

    def test_gateway_call_is_attributed_to_current_stage(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TRACE_ENABLED", "1")
        monkeypatch.setenv("TRACE_STORE", "memory")
        reset_trace_runtime()
        try:
            gateway = ModelGateway(
                [ModelSpec(name="offline", provider="offline")],
                routes={"default": ["offline"]},
            )
            client = LLMClient(gateway=gateway)
            with (
                trace_scope(request_id="req-node", task="q"),
                observe("answer_generation"),
            ):
                client.generate("system", "hello")
            rows = get_trace_service().list_model_calls(request_id="req-node")
            assert len(rows) == 1
            assert rows[0]["node"] == "answer_generation"
        finally:
            reset_trace_runtime()

    def test_trace_context_keeps_existing_values(self) -> None:
        with (
            trace_scope(request_id="r", task="t", department_id="d"),
            trace_scope(task="t2"),
        ):
            context = get_trace_context()
            assert context.request_id == "r"
            assert context.task == "t2"
            assert context.department_id == "d"
