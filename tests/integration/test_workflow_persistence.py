"""Phase 4.2 real-PostgreSQL workflow persistence / checkpointer tests.

Run with a real database only (same guard as Phase 1.1 / 4.1)::

    $env:POSTGRES_INTEGRATION='1'
    $env:POSTGRES_ENABLED='true'
    $env:POSTGRES_HOST='127.0.0.1'
    $env:POSTGRES_PORT='55432'
    $env:POSTGRES_DB='eae_test'
    $env:POSTGRES_USER='eae'
    $env:POSTGRES_PASSWORD='<local test password>'
    $env:WORKFLOWS_STORE='postgres'
    $env:WORKFLOWS_CHECKPOINTER='postgres'
    python -m pytest tests/integration/test_workflow_persistence.py -q

The suite refuses to touch a database whose name does not end in ``_test``.

Two things are proven here:

1. ``workflow_runs`` / ``workflow_events`` persistence (CRUD, idempotency,
   cascade, survival across an engine restart);
2. a ``waiting_approval`` run paused by LangGraph ``interrupt()`` survives a
   full restart because its checkpoint lives in PostgreSQL, and
   ``Command(resume=...)`` finishes it after the human approval.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from src.core.config_loader import (
    DatabaseSettings,
    SkillSettings,
    WorkflowSettings,
    get_settings,
)
from src.db.config import build_database_url, build_libpq_dsn
from src.db.database import Database, reset_database
from src.db.repositories.approval_repository import PostgresApprovalRepository
from src.skills import (
    CallableCapabilityProvider,
    CapabilityRegistry,
    SkillDefinition,
    SkillEngine,
    SkillRegistry,
    SkillStep,
)
from src.skills.approval_queue import ApprovalQueue, QueueApprovalGate
from src.workflows.models import WorkflowDefinition, WorkflowRegistry, WorkflowStep
from src.workflows.runner import WorkflowRunner
from src.workflows.store import PostgresWorkflowRepository

if os.environ.get("POSTGRES_INTEGRATION") != "1":
    pytest.skip(
        "set POSTGRES_INTEGRATION=1 with a real PostgreSQL test database",
        allow_module_level=True,
    )

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def event_loop_policy():
    """psycopg's async driver refuses Windows' default Proactor loop.

    Scoped to this module so the rest of the suite keeps the default policy.
    """
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.get_event_loop_policy()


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
        connection.execute(text("DELETE FROM workflow_events"))
        connection.execute(text("DELETE FROM workflow_runs"))
        connection.execute(text("DELETE FROM skill_approvals"))
    return database


def _run_record(
    run_id: str,
    *,
    status: str = "pending",
    workflow_key: str = "demo_flow",
    idempotency_key: str | None = None,
    department_id: str | None = None,
) -> dict[str, Any]:
    now = "2026-12-11T08:00:00Z"
    return {
        "id": run_id,
        "department_id": department_id,
        "workflow_key": workflow_key,
        "workflow_name": "Demo Flow",
        "definition_version": 1,
        "status": status,
        "current_step": None,
        "thread_id": run_id,
        "idempotency_key": idempotency_key,
        "retry_of": None,
        "inputs": {"text": "hello", "send": True},
        "results": {},
        "error": None,
        "requested_by": "alice",
        "created_at": now,
        "updated_at": now,
        "completed_at": None,
    }


def _event(run_id: str, event_type: str, *, step_id: str | None = None) -> dict:
    return {
        "id": uuid.uuid4().hex,
        "run_id": run_id,
        "type": event_type,
        "step_id": step_id,
        "status": "running",
        "data": {"ok": True, "password": "***"},
        "created_at": "2026-12-11T08:00:01Z",
    }


class TestMigration:
    def test_tables_and_columns(self, migrated: Database) -> None:
        inspector = inspect(migrated.engine)
        tables = set(inspector.get_table_names())
        assert {"workflow_runs", "workflow_events"} <= tables
        run_columns = {
            col["name"] for col in inspector.get_columns("workflow_runs")
        }
        assert {
            "id",
            "department_id",
            "workflow_key",
            "workflow_name",
            "definition_version",
            "status",
            "current_step",
            "thread_id",
            "idempotency_key",
            "retry_of",
            "inputs",
            "results",
            "error",
            "requested_by",
            "created_at",
            "updated_at",
            "completed_at",
        } <= run_columns
        event_columns = {
            col["name"] for col in inspector.get_columns("workflow_events")
        }
        assert {
            "id",
            "run_id",
            "type",
            "step_id",
            "status",
            "data",
            "created_at",
        } <= event_columns

    def test_upgrade_is_idempotent(
        self, migrated: Database, alembic_cfg: Config,
    ) -> None:
        command.upgrade(alembic_cfg, "head")

    def test_libpq_dsn_strips_driver(self, db_settings: DatabaseSettings) -> None:
        dsn = build_libpq_dsn(db_settings)
        assert dsn.startswith("postgresql://")
        assert "+psycopg" not in dsn


class TestPostgresWorkflowRepository:
    def test_create_get_and_list(self, migrated: Database) -> None:
        repo = PostgresWorkflowRepository(migrated)
        created, was_created = repo.create_run(_run_record("r-1"))
        assert was_created is True
        assert created["status"] == "pending"
        assert created["inputs"] == {"text": "hello", "send": True}

        fetched = repo.get_run("r-1")
        assert fetched is not None
        assert fetched["thread_id"] == "r-1"
        assert repo.count_runs() == 1
        assert [r["id"] for r in repo.list_runs()] == ["r-1"]

    def test_idempotency_key_returns_existing(self, migrated: Database) -> None:
        repo = PostgresWorkflowRepository(migrated)
        first, created_first = repo.create_run(
            _run_record("r-1", idempotency_key="same-key"),
        )
        second, created_second = repo.create_run(
            _run_record("r-2", idempotency_key="same-key"),
        )
        assert created_first is True
        assert created_second is False
        assert second["id"] == first["id"]
        assert repo.count_runs() == 1
        assert repo.find_idempotency("same-key")["id"] == "r-1"

    def test_update_run_and_results(self, migrated: Database) -> None:
        repo = PostgresWorkflowRepository(migrated)
        repo.create_run(_run_record("r-1"))
        updated = repo.update_run(
            "r-1",
            {
                "status": "succeeded",
                "current_step": "notify",
                "results": {"notify": {"ok": True}},
                "completed_at": "2026-12-11T08:05:00Z",
            },
        )
        assert updated is not None
        assert updated["status"] == "succeeded"
        assert updated["current_step"] == "notify"
        assert updated["results"]["notify"]["ok"] is True
        assert updated["completed_at"] == "2026-12-11T08:05:00Z"
        assert repo.update_run("missing", {"status": "failed"}) is None

    def test_list_filters_and_count(self, migrated: Database) -> None:
        with migrated.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO departments (id, code, name) "
                    "VALUES ('d1', 'dept-d1', 'Dept D1') "
                    "ON CONFLICT (id) DO NOTHING"
                )
            )
        repo = PostgresWorkflowRepository(migrated)
        repo.create_run(_run_record("r-1", status="waiting_approval"))
        repo.create_run(
            _run_record("r-2", status="succeeded", workflow_key="other_flow"),
        )
        repo.create_run(_run_record("r-3", department_id="d1"))

        assert repo.count_runs() == 3
        assert repo.count_runs(status="waiting_approval") == 1
        assert repo.count_runs(workflow_key="other_flow") == 1
        assert len(
            repo.list_runs(department_id="d1", department_scoped=True),
        ) == 1
        assert len(
            repo.list_runs(department_id="d2", department_scoped=True),
        ) == 0

    def test_events_and_cascade(self, migrated: Database) -> None:
        repo = PostgresWorkflowRepository(migrated)
        repo.create_run(_run_record("r-1"))
        repo.add_event(_event("r-1", "run_started"))
        repo.add_event(_event("r-1", "step_started", step_id="notify"))
        events = repo.list_events("r-1")
        assert [e["type"] for e in events] == ["run_started", "step_started"]
        assert events[1]["step_id"] == "notify"
        assert events[0]["data"]["ok"] is True

        # Deleting the run cascades to its events.
        with migrated.engine.begin() as connection:
            connection.execute(text("DELETE FROM workflow_runs WHERE id = 'r-1'"))
        assert repo.list_events("r-1") == []

    def test_survives_engine_restart(self, db_settings: DatabaseSettings) -> None:
        reset_database()
        first = Database(db_settings)
        try:
            command.upgrade(
                Config(str(_PROJECT_ROOT / "alembic.ini")), "head",
            )
            with first.engine.begin() as connection:
                connection.execute(text("DELETE FROM workflow_events"))
                connection.execute(text("DELETE FROM workflow_runs"))
            repo = PostgresWorkflowRepository(first)
            repo.create_run(_run_record("r-restart", status="waiting_approval"))
            repo.add_event(_event("r-restart", "approval_required"))
        finally:
            first.dispose()
            reset_database()

        second = Database(db_settings)
        try:
            repo = PostgresWorkflowRepository(second)
            record = repo.get_run("r-restart")
            assert record is not None
            assert record["status"] == "waiting_approval"
            assert [e["type"] for e in repo.list_events("r-restart")] == [
                "approval_required",
            ]
        finally:
            second.dispose()
            reset_database()


# -- end-to-end: interrupt pause survives a restart ---------------------------


class _Recorder:
    def __init__(self) -> None:
        self.sends: list[dict[str, Any]] = []

    def send(self, **kwargs: Any) -> dict[str, Any]:
        self.sends.append(kwargs)
        return {"sent": True}


def _demo_skill() -> SkillDefinition:
    return SkillDefinition(
        name="restart_demo",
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
        steps=[
            SkillStep(
                id="prepare",
                capability="demo.prepare",
                input={"text": {"$input": "text"}},
            ),
            SkillStep(
                id="send",
                capability="demo.send",
                risk_level="high",
                input={"text": {"$step": "prepare", "path": "text"}},
                when={"$input": "send", "default": False},
            ),
        ],
    )


def _build_runner(
    database: Database,
) -> tuple[WorkflowRunner, _Recorder, ApprovalQueue]:
    recorder = _Recorder()
    capabilities = CapabilityRegistry()
    capabilities.register(
        "demo.prepare",
        CallableCapabilityProvider(lambda **kw: {"text": str(kw.get("text", ""))}),
    )
    capabilities.register("demo.send", CallableCapabilityProvider(recorder.send))

    skills = SkillRegistry()
    skills.register(_demo_skill())
    queue = ApprovalQueue(
        PostgresApprovalRepository(database), four_eyes=True, expiry_seconds=3600,
    )
    engine = SkillEngine(
        skills,
        capabilities,
        SkillSettings(enabled=True, audit_limit=100),
        approval_gate=QueueApprovalGate(queue),
    )
    workflows = WorkflowRegistry()
    workflows.register(
        WorkflowDefinition(
            key="restart_flow",
            name="Restart Flow",
            steps=[
                WorkflowStep(
                    id="notify",
                    skill="restart_demo",
                    inputs={
                        "text": {"$input": "text"},
                        "send": {"$input": "send", "default": True},
                    },
                )
            ],
        )
    )
    runner = WorkflowRunner(
        PostgresWorkflowRepository(database),
        workflows,
        engine,
        queue,
        WorkflowSettings(enabled=True, store="postgres", checkpointer="postgres"),
    )
    return runner, recorder, queue


class TestCheckpointerRestart:
    async def test_waiting_run_resumes_after_restart(
        self,
        db_settings: DatabaseSettings,
        alembic_cfg: Config,
    ) -> None:
        # -- first process: start the run, pause on the interrupt ------------
        reset_database()
        first = Database(db_settings)
        try:
            command.upgrade(alembic_cfg, "head")
            with first.engine.begin() as connection:
                connection.execute(text("DELETE FROM workflow_events"))
                connection.execute(text("DELETE FROM workflow_runs"))
                connection.execute(text("DELETE FROM skill_approvals"))
            runner1, recorder1, _ = _build_runner(first)
            run = await runner1.start(
                runner1.registry.get("restart_flow"),
                {"text": "hello", "send": True},
                user={"username": "alice"},
            )
            assert run["status"] == "waiting_approval"
            assert run["current_step"] == "notify"
            assert recorder1.sends == []
            run_id = run["id"]
            pending = [e for e in runner1.events(run_id) if e["type"] == "approval_required"]
            assert pending
        finally:
            first.dispose()
            reset_database()

        # -- second process: fresh connections, same database ----------------
        second = Database(db_settings)
        try:
            runner2, recorder2, queue2 = _build_runner(second)
            assert runner2.get_run(run_id)["status"] == "waiting_approval"
            approvals = queue2.list(run_id=f"{run_id}:notify")
            assert len(approvals) == 1 and approvals[0]["status"] == "pending"
            queue2.decide(
                approvals[0]["id"], status="approved", decided_by="boss",
            )

            resumed = await runner2.resume(
                run_id, user={"username": "boss"},
            )
            assert resumed["status"] == "succeeded"
            assert len(recorder2.sends) == 1
            assert resumed["results"]["notify"]["status"] == "succeeded"

            types = [e["type"] for e in runner2.events(run_id)]
            assert "run_resumed" in types
            assert "run_succeeded" in types
        finally:
            second.dispose()
            reset_database()
