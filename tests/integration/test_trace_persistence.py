"""Phase 5.2 real-PostgreSQL trace persistence tests.

Run with a real database only (same guard as the other persistence suites)::

    $env:POSTGRES_INTEGRATION='1'
    $env:POSTGRES_ENABLED='true'
    $env:POSTGRES_HOST='127.0.0.1'
    $env:POSTGRES_PORT='55432'
    $env:POSTGRES_DB='eae_test'
    $env:POSTGRES_USER='eae'
    $env:POSTGRES_PASSWORD='<local test password>'
    python -m pytest tests/integration/test_trace_persistence.py -q

The suite refuses to touch a database whose name does not end in ``_test``.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from src.core.config_loader import DatabaseSettings, get_settings
from src.core.model_gateway import Usage
from src.db.config import build_database_url
from src.db.database import Database, reset_database
from src.trace.context import trace_scope
from src.trace.repository import PostgresTraceRepository
from src.trace.service import TraceService

if os.environ.get("POSTGRES_INTEGRATION") != "1":
    pytest.skip(
        "set POSTGRES_INTEGRATION=1 with a real PostgreSQL test database",
        allow_module_level=True,
    )

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def db_settings() -> DatabaseSettings:
    settings = get_settings().database
    if not settings.configured:
        pytest.fail(
            "POSTGRES_INTEGRATION=1 but PostgreSQL is not configured "
            "(POSTGRES_ENABLED/POSTGRES_* or DATABASE_URL)"
        )
    database_name = build_database_url(settings).database or ""
    if not database_name.endswith("_test"):
        pytest.fail(
            f"refusing destructive persistence tests against non-test database "
            f"{database_name!r}; use a name ending in '_test'"
        )
    return settings


@pytest.fixture()
def database(db_settings: DatabaseSettings):
    reset_database()
    db = Database(db_settings)
    try:
        yield db
    finally:
        db.dispose()
        reset_database()


@pytest.fixture()
def alembic_cfg() -> Config:
    cfg = Config(str(_PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_PROJECT_ROOT / "alembic"))
    return cfg


@pytest.fixture()
def migrated(database: Database, alembic_cfg: Config):
    command.upgrade(alembic_cfg, "head")
    with database.engine.begin() as connection:
        connection.execute(text("DELETE FROM task_events"))
        connection.execute(text("DELETE FROM tool_invocations"))
        connection.execute(text("DELETE FROM model_calls"))
    return database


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


class TestMigration:
    def test_tables_and_columns(self, migrated: Database) -> None:
        inspector = inspect(migrated.engine)
        tables = set(inspector.get_table_names())
        assert {"model_calls", "tool_invocations", "task_events"} <= tables

        model_columns = {
            col["name"] for col in inspector.get_columns("model_calls")
        }
        assert {
            "id",
            "seq",
            "department_id",
            "request_id",
            "task",
            "node",
            "model",
            "provider",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "cost_usd",
            "latency_ms",
            "attempts",
            "fallback_from",
            "offline",
            "estimated_tokens",
            "created_at",
        } <= model_columns

        tool_columns = {
            col["name"] for col in inspector.get_columns("tool_invocations")
        }
        assert {"tool", "ok", "error", "duration_ms", "audit_id"} <= tool_columns

        event_columns = {
            col["name"] for col in inspector.get_columns("task_events")
        }
        assert {"type", "node", "status", "data"} <= event_columns


class TestRepository:
    def test_model_calls_filters_and_cost_aggregation(
        self, migrated: Database,
    ) -> None:
        repo = PostgresTraceRepository(migrated)
        repo.add_model_calls(
            [
                {
                    "id": str(uuid.uuid4()),
                    "department_id": None,
                    "request_id": "req-1",
                    "task": "weekly",
                    "node": "answer",
                    "model": "a",
                    "provider": "openai",
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "total_tokens": 150,
                    "cost_usd": 0.002,
                    "latency_ms": 10.0,
                    "attempts": 1,
                    "fallback_from": None,
                    "offline": False,
                    "estimated_tokens": False,
                    "created_at": "2026-12-11T08:00:00Z",
                },
                {
                    "id": str(uuid.uuid4()),
                    "department_id": None,
                    "request_id": "req-1",
                    "task": "weekly",
                    "node": "intent",
                    "model": "b",
                    "provider": "openai",
                    "prompt_tokens": 20,
                    "completion_tokens": 10,
                    "total_tokens": 30,
                    "cost_usd": 0.001,
                    "latency_ms": 4.0,
                    "attempts": 1,
                    "fallback_from": "a",
                    "offline": False,
                    "estimated_tokens": False,
                    "created_at": "2026-12-11T08:00:01Z",
                },
                {
                    "id": str(uuid.uuid4()),
                    "department_id": None,
                    "request_id": "req-2",
                    "task": "other",
                    "node": None,
                    "model": "a",
                    "provider": "openai",
                    "prompt_tokens": 5,
                    "completion_tokens": 5,
                    "total_tokens": 10,
                    "cost_usd": 0.0005,
                    "latency_ms": 1.0,
                    "attempts": 1,
                    "fallback_from": None,
                    "offline": False,
                    "estimated_tokens": True,
                    "created_at": "2026-12-11T08:00:02Z",
                },
            ]
        )

        rows = repo.list_model_calls(request_id="req-1")
        assert len(rows) == 2
        # newest first
        assert [row["node"] for row in rows] == ["intent", "answer"]
        assert repo.count_model_calls(task="weekly") == 2
        assert repo.list_model_calls(model="a")[0]["request_id"] == "req-2"

        summary = repo.cost_summary(task="weekly")
        assert summary["calls"] == 2
        assert summary["total_tokens"] == 180
        assert summary["cost_usd"] == pytest.approx(0.003)
        assert summary["by_model"]["a"]["cost_usd"] == pytest.approx(0.002)

    def test_events_and_tools_round_trip(self, migrated: Database) -> None:
        repo = PostgresTraceRepository(migrated)
        repo.add_tool_invocations(
            [
                {
                    "id": str(uuid.uuid4()),
                    "request_id": "req-tools",
                    "task": "q",
                    "tool": "sql",
                    "ok": True,
                    "error": None,
                    "duration_ms": 3.5,
                    "audit_id": "a1",
                    "evidence_ref": "ev-1",
                    "created_at": "2026-12-11T08:00:00Z",
                },
                {
                    "id": str(uuid.uuid4()),
                    "request_id": "req-tools",
                    "task": "q",
                    "tool": "rag",
                    "ok": False,
                    "error": "boom",
                    "duration_ms": None,
                    "audit_id": "a2",
                    "evidence_ref": None,
                    "created_at": "2026-12-11T08:00:01Z",
                },
            ]
        )
        repo.add_task_events(
            [
                {
                    "id": str(uuid.uuid4()),
                    "request_id": "req-tools",
                    "task": "q",
                    "type": "task_started",
                    "node": None,
                    "status": "running",
                    "data": {"question_chars": 3},
                    "created_at": "2026-12-11T08:00:00Z",
                },
                {
                    "id": str(uuid.uuid4()),
                    "request_id": "req-tools",
                    "task": "q",
                    "type": "task_finished",
                    "node": None,
                    "status": "ok",
                    "data": {"total_ms": 12},
                    "created_at": "2026-12-11T08:00:02Z",
                },
            ]
        )

        failed = repo.list_tool_invocations(request_id="req-tools", ok=False)
        assert [row["tool"] for row in failed] == ["rag"]
        assert failed[0]["error"] == "boom"
        assert repo.count_tool_invocations(request_id="req-tools") == 2

        events = repo.list_task_events(request_id="req-tools")
        assert [row["type"] for row in events] == [
            "task_finished", "task_started",
        ]
        assert events[0]["data"] == {"total_ms": 12}

    def test_rows_survive_an_engine_restart(
        self, migrated: Database, db_settings: DatabaseSettings,
    ) -> None:
        repo = PostgresTraceRepository(migrated)
        repo.add_model_calls(
            [
                {
                    "id": str(uuid.uuid4()),
                    "request_id": "req-restart",
                    "model": "m1",
                    "provider": "openai",
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                    "cost_usd": 0.0,
                    "latency_ms": 1.0,
                    "attempts": 1,
                    "created_at": "2026-12-11T08:00:00Z",
                }
            ]
        )
        migrated.dispose()
        reset_database()

        reopened = Database(db_settings)
        try:
            rows = PostgresTraceRepository(reopened).list_model_calls(
                request_id="req-restart",
            )
            assert len(rows) == 1
            assert rows[0]["model"] == "m1"
            assert rows[0]["total_tokens"] == 2
        finally:
            reopened.dispose()
            reset_database()


class TestServiceOnPostgres:
    def test_end_to_end_trace_and_cost(self, migrated: Database) -> None:
        service = TraceService(PostgresTraceRepository(migrated))
        with trace_scope(request_id="req-e2e", task="q", department_id=None):
            service.record_event("task_started", status="running")
            service.record_model_usage(_usage())
            service.record_tool_calls([{"tool": "sql", "ok": True}])
            service.record_event("task_finished", status="ok")

        trace = service.task_trace("req-e2e")
        assert trace["enabled"] is True
        assert [e["type"] for e in trace["events"]] == [
            "task_started", "task_finished",
        ]
        assert len(trace["model_calls"]) == 1
        assert trace["model_calls"][0]["model"] == "m1"
        assert len(trace["tool_invocations"]) == 1
        assert trace["costs"]["total_tokens"] == 150
        assert trace["costs"]["cost_usd"] == pytest.approx(0.002)
