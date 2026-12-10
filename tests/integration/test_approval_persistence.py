"""Phase 4.1 real-PostgreSQL approval queue tests.

Run with a real database only (same guard as Phase 1.1)::

    $env:POSTGRES_INTEGRATION='1'
    $env:POSTGRES_ENABLED='true'
    $env:POSTGRES_HOST='127.0.0.1'
    $env:POSTGRES_PORT='55432'
    $env:POSTGRES_DB='eae_test'
    $env:POSTGRES_USER='eae'
    $env:POSTGRES_PASSWORD='<local test password>'
    python -m pytest tests/integration/test_approval_persistence.py -q

The suite refuses to touch a database whose name does not end in ``_test``.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from src.core.config_loader import DatabaseSettings, get_settings
from src.db.config import build_database_url
from src.db.database import Database, reset_database
from src.db.repositories.approval_repository import PostgresApprovalRepository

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
        connection.execute(text("DELETE FROM skill_approvals"))
    return database


def _ts(offset_seconds: int = 0) -> str:
    moment = datetime(2026, 12, 10, 8, 0, 0, tzinfo=UTC) + timedelta(
        seconds=offset_seconds
    )
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(
    approval_id: str,
    *,
    run_id: str = "run-1",
    step_id: str = "send",
    status: str = "pending",
    offset: int = 0,
    department_id: str | None = None,
) -> dict:
    return {
        "id": approval_id,
        "department_id": department_id,
        "run_id": run_id,
        "skill": "weekly_report",
        "version": "1.0.0",
        "step_id": step_id,
        "capability": "email.send",
        "risk_level": "high",
        "status": status,
        "requested_by": "alice",
        "reason": "high-risk step",
        "payload": {"inputs": {"recipient": "boss@example.com"}, "password": "***"},
        "decided_by": None,
        "decided_at": None,
        "comment": "",
        "expires_at": _ts(3600 + offset),
        "created_at": _ts(offset),
    }


class TestMigration:
    def test_table_and_columns(self, migrated: Database) -> None:
        inspector = inspect(migrated.engine)
        assert "skill_approvals" in inspector.get_table_names()
        columns = {col["name"] for col in inspector.get_columns("skill_approvals")}
        assert {
            "id",
            "run_id",
            "skill",
            "version",
            "step_id",
            "capability",
            "risk_level",
            "status",
            "requested_by",
            "department_id",
            "reason",
            "payload",
            "decided_by",
            "decided_at",
            "comment",
            "expires_at",
            "created_at",
        } <= columns

    def test_upgrade_is_idempotent(self, migrated: Database, alembic_cfg: Config) -> None:
        # ``upgrade head`` a second time must be a no-op.
        command.upgrade(alembic_cfg, "head")


class TestPostgresApprovalRepository:
    def test_create_get_and_find(self, migrated: Database) -> None:
        repo = PostgresApprovalRepository(migrated)
        created = repo.create(_record("a-1"))
        assert created["status"] == "pending"
        assert created["payload"]["inputs"]["recipient"] == "boss@example.com"
        assert created["expires_at"] == _ts(3600)

        assert repo.get("a-1")["id"] == "a-1"
        found = repo.find_run_step("run-1", "send")
        assert found is not None
        assert found["id"] == "a-1"

    def test_create_is_idempotent_per_run_step(self, migrated: Database) -> None:
        repo = PostgresApprovalRepository(migrated)
        first = repo.create(_record("a-1"))
        second = repo.create(_record("a-2"))
        assert second["id"] == first["id"]
        assert repo.count() == 1

    def test_list_filters(self, migrated: Database) -> None:
        with migrated.engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO departments (id, code, name) "
                    "VALUES ('d1', 'dept-d1', 'Dept D1') "
                    "ON CONFLICT (id) DO NOTHING"
                )
            )
        repo = PostgresApprovalRepository(migrated)
        repo.create(_record("a-1", run_id="run-1", step_id="send"))
        repo.create(_record("a-2", run_id="run-2", step_id="notify"))
        repo.create(_record("a-3", run_id="run-3", department_id="d1"))

        assert repo.count() == 3
        assert len(repo.list(run_id="run-1")) == 1
        assert len(repo.list(status="pending")) == 3
        assert len(
            repo.list(department_id="d1", department_scoped=True),
        ) == 1
        assert len(
            repo.list(department_id="d2", department_scoped=True),
        ) == 0

    def test_decide_is_atomic(self, migrated: Database) -> None:
        repo = PostgresApprovalRepository(migrated)
        repo.create(_record("a-1"))
        approved = repo.decide(
            "a-1", status="approved", decided_by="boss", comment="lgtm",
        )
        assert approved is not None
        assert approved["status"] == "approved"
        assert approved["decided_by"] == "boss"
        assert approved["comment"] == "lgtm"
        assert approved["decided_at"]

        # A second decision must not overwrite the first one.
        again = repo.decide("a-1", status="rejected", decided_by="other")
        assert again is not None
        assert again["status"] == "approved"
        assert again["decided_by"] == "boss"

        assert repo.decide("missing", status="approved", decided_by="boss") is None

    def test_expire_due(self, migrated: Database) -> None:
        repo = PostgresApprovalRepository(migrated)
        repo.create(_record("a-1", run_id="run-1", step_id="send"))
        repo.create(_record("a-2", run_id="run-2", step_id="send"))
        future = datetime(2030, 1, 1, tzinfo=UTC)
        assert repo.expire_due(future) == 2
        assert repo.count(status="expired") == 2
        assert repo.expire_due(future) == 0

    def test_survives_engine_restart(self, db_settings: DatabaseSettings) -> None:
        reset_database()
        first = Database(db_settings)
        try:
            command.upgrade(
                Config(str(_PROJECT_ROOT / "alembic.ini")),
                "head",
            )
            with first.engine.begin() as connection:
                connection.execute(text("DELETE FROM skill_approvals"))
            PostgresApprovalRepository(first).create(_record("a-restart"))
        finally:
            first.dispose()
            reset_database()

        second = Database(db_settings)
        try:
            repo = PostgresApprovalRepository(second)
            record = repo.get("a-restart")
            assert record is not None
            assert record["status"] == "pending"
            assert record["payload"]["inputs"]["recipient"] == "boss@example.com"
        finally:
            second.dispose()
            reset_database()
