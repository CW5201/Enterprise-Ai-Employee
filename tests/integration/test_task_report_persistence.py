"""Phase 1.2 real-PostgreSQL tests: Task / Report persistence.

Run with a real database only (same guard as Phase 1.1)::

    $env:POSTGRES_INTEGRATION='1'
    $env:POSTGRES_ENABLED='true'
    $env:POSTGRES_HOST='127.0.0.1'
    $env:POSTGRES_PORT='55432'
    $env:POSTGRES_DB='eae_test'
    $env:POSTGRES_USER='eae'
    $env:POSTGRES_PASSWORD='<local test password>'
    python -m pytest tests/integration/test_task_report_persistence.py -q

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
from src.db.repositories.report_repository import PostgresReportRepository
from src.db.repositories.task_repository import PostgresTaskRepository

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
        connection.execute(text("DELETE FROM tasks"))
        connection.execute(text("DELETE FROM reports"))
    return database


def _ts(offset_seconds: int = 0) -> str:
    moment = datetime(2026, 12, 7, 8, 0, 0, tzinfo=UTC) + timedelta(
        seconds=offset_seconds
    )
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _task_record(
    task_id: str,
    *,
    seq_offset: int = 0,
    status: str = "completed",
    answer: str = "answer",
    latency_ms: float | None = 1.5,
) -> dict:
    return {
        "id": task_id,
        "seq": seq_offset,
        "question": f"question {task_id}",
        "status": status,
        "route": "sql",
        "answer": answer,
        "created_at": _ts(seq_offset),
        "completed_at": _ts(seq_offset),
        "latency_ms": latency_ms,
    }


def _report_record(
    report_id: str,
    *,
    seq_offset: int = 0,
    request_id: str = "req-1",
    markdown: str = "# report",
) -> dict:
    return {
        "id": report_id,
        "seq": seq_offset,
        "title": f"title {report_id}",
        "question": f"question {report_id}",
        "request_id": request_id,
        "created_at": _ts(seq_offset),
        "format": "markdown",
        "markdown": markdown,
        "content_chars": len(markdown),
        "evidence_count": 2,
        "supported_claims": 1,
        "unsupported_claims": 0,
        "conflicts": 0,
    }


@pytest.mark.integration
class TestTaskRepository:
    def test_upsert_get_and_order(self, migrated: Database) -> None:
        repo = PostgresTaskRepository(migrated)
        repo.upsert(_task_record("t1", seq_offset=1))
        repo.upsert(_task_record("t2", seq_offset=2))
        repo.upsert(_task_record("t3", seq_offset=3))

        assert [r["id"] for r in repo.list()] == ["t3", "t2", "t1"]

        row = repo.get("t2")
        assert row is not None
        assert row["question"] == "question t2"
        assert row["status"] == "completed"
        assert row["latency_ms"] == 1.5
        assert row["created_at"] == _ts(2)

    def test_upsert_updates_without_duplicating(self, migrated: Database) -> None:
        repo = PostgresTaskRepository(migrated)
        repo.upsert(_task_record("t1", status="running", answer="", latency_ms=None))
        first = repo.get("t1")
        assert first is not None

        repo.upsert(_task_record("t1", status="completed", answer="done", latency_ms=9.9))
        second = repo.get("t1")
        assert second is not None
        assert second["status"] == "completed"
        assert second["answer"] == "done"
        assert second["latency_ms"] == 9.9
        # Updating keeps the original ordering key.
        assert second["seq"] == first["seq"]
        assert len(repo.list()) == 1

    def test_prune_keeps_newest_rows(self, migrated: Database) -> None:
        repo = PostgresTaskRepository(migrated)
        for i in range(5):
            repo.upsert(_task_record(f"t{i}", seq_offset=i))
        repo.prune(3)

        remaining = [r["id"] for r in repo.list()]
        assert remaining == ["t4", "t3", "t2"]
        assert repo.get("t0") is None


@pytest.mark.integration
class TestReportRepository:
    def test_upsert_get_and_order(self, migrated: Database) -> None:
        repo = PostgresReportRepository(migrated)
        repo.upsert(_report_record("r1", seq_offset=1, markdown="# one"))
        repo.upsert(_report_record("r2", seq_offset=2, markdown="# two"))

        assert [r["id"] for r in repo.list()] == ["r2", "r1"]
        row = repo.get("r1")
        assert row is not None
        assert row["markdown"] == "# one"
        assert row["content_chars"] == len("# one")
        assert row["evidence_count"] == 2
        assert row["created_at"] == _ts(1)

    def test_prune_keeps_newest_rows(self, migrated: Database) -> None:
        repo = PostgresReportRepository(migrated)
        for i in range(4):
            repo.upsert(_report_record(f"r{i}", seq_offset=i))
        repo.prune(2)

        assert [r["id"] for r in repo.list()] == ["r3", "r2"]
        assert repo.get("r0") is None


@pytest.mark.integration
class TestAlembicPersistenceMigration:
    def test_persistence_tables_and_columns(self, migrated: Database) -> None:
        inspector = inspect(migrated.engine)
        assert {"tasks", "reports", "system_metadata"} <= set(
            inspector.get_table_names()
        )
        task_columns = {c["name"] for c in inspector.get_columns("tasks")}
        assert task_columns == {
            "id", "seq", "question", "status", "route", "answer",
            "created_at", "completed_at", "latency_ms",
        }
        report_columns = {c["name"] for c in inspector.get_columns("reports")}
        assert report_columns == {
            "id", "seq", "title", "question", "request_id", "created_at",
            "format", "markdown", "content_chars", "evidence_count",
            "supported_claims", "unsupported_claims", "conflicts",
        }
        assert "ix_reports_request_id" in {
            i["name"] for i in inspector.get_indexes("reports")
        }

    def test_downgrade_to_phase_1_1_and_back(
        self, migrated: Database, alembic_cfg: Config,
    ) -> None:
        command.downgrade(alembic_cfg, "0001_initial_infrastructure")
        tables = set(inspect(migrated.engine).get_table_names())
        assert "tasks" not in tables
        assert "reports" not in tables
        assert "system_metadata" in tables

        command.upgrade(alembic_cfg, "head")
        tables = set(inspect(migrated.engine).get_table_names())
        assert {"tasks", "reports"} <= tables

    def test_metadata_and_migrations_are_in_sync(
        self, migrated: Database, alembic_cfg: Config,
    ) -> None:
        command.check(alembic_cfg)


@pytest.mark.integration
class TestApiRestartRecovery:
    def test_tasks_and_reports_survive_memory_clear(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("TASK_STORE_BACKEND", "postgres")
        monkeypatch.setenv("REPORT_STORE_BACKEND", "postgres")

        import src.api.main as main_module
        from src.api.routes import reports as reports_route
        from src.api.routes import tasks as tasks_route

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())

        from fastapi.testclient import TestClient

        tasks_route._tasks.clear()
        reports_route._reports.clear()

        with TestClient(main_module.create_app()) as client:
            task = tasks_route.record_task(
                question="重启恢复任务",
                status="completed",
                route="sql",
                answer="销售额 12345",
                latency_ms=12.3,
            )
            report = reports_route.record_run_report(
                request_id=task.id,
                question="重启恢复任务",
                answer="销售额 12345",
            )

            # Simulate a process restart: the in-memory stores are empty, the
            # database still has the rows.
            tasks_route._tasks.clear()
            reports_route._reports.clear()

            listing = client.get("/api/tasks").json()
            assert any(t["id"] == task.id for t in listing)
            detail = client.get(f"/api/tasks/{task.id}").json()
            assert detail["question"] == "重启恢复任务"
            assert detail["answer"] == "销售额 12345"

            reports = client.get("/api/reports").json()
            assert any(r["id"] == report.id for r in reports)
            report_detail = client.get(f"/api/reports/{report.id}").json()
            assert "## 答案" in report_detail["markdown"]
            download = client.get(f"/api/reports/{report.id}/download")
            assert download.status_code == 200
            assert "## 答案" in download.text

    def test_database_failure_falls_back_to_memory(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import reports as reports_route
        from src.api.routes import tasks as tasks_route

        class _BrokenRepo:
            def upsert(self, record: dict) -> None:
                raise RuntimeError("database down")

            def list(self, limit: int = 200) -> list[dict]:
                raise RuntimeError("database down")

            def get(self, record_id: str) -> dict | None:
                raise RuntimeError("database down")

            def prune(self, max_rows: int) -> None:
                raise RuntimeError("database down")

        tasks_route._tasks.clear()
        reports_route._reports.clear()
        task = tasks_route.record_task(
            question="内存回退", status="completed", answer="ok",
        )
        report = reports_route.record_run_report(
            request_id=task.id, question="内存回退", answer="ok",
        )

        monkeypatch.setattr(tasks_route, "_task_repository", lambda: _BrokenRepo())
        monkeypatch.setattr(reports_route, "_report_repository", lambda: _BrokenRepo())

        assert any(t.id == task.id for t in tasks_route.list_tasks())
        assert tasks_route.get_task(task.id).id == task.id
        assert any(r.id == report.id for r in reports_route.list_reports())
        assert reports_route._get(report.id)["id"] == report.id
