"""Phase 1.2 / 1.4 real-PostgreSQL tests: Task / Report / Audit persistence.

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
from fastapi import Response
from sqlalchemy import inspect, text

from src.core.audit_chain import verify_chain
from src.core.config_loader import DatabaseSettings, get_settings
from src.db.config import build_database_url
from src.db.database import Database, reset_database
from src.db.repositories.audit_repository import PostgresAuditRepository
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
        connection.execute(text("DELETE FROM audit_logs"))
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


def _audit_record(
    audit_pk: str,
    *,
    seq_offset: int = 0,
    request_id: str = "req-1",
    tool: str = "sql",
    ok: bool = True,
    error: str | None = None,
    payload: dict | None = None,
) -> dict:
    return {
        "id": audit_pk,
        "seq": seq_offset,
        "request_id": request_id,
        "question": f"question {audit_pk}",
        "tool": tool,
        "ok": ok,
        "error": error,
        "evidence_ref": f"ev-{audit_pk}",
        "duration_ms": 1.5,
        "audit_id": f"{request_id}-step{seq_offset}",
        "input": payload or {"sql": "SELECT 1"},
        "created_at": _ts(seq_offset),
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
class TestAuditRepository:
    def test_add_list_get_and_filters(self, migrated: Database) -> None:
        repo = PostgresAuditRepository(migrated)
        repo.add_many([
            _audit_record("a1", seq_offset=1, request_id="req-a", tool="sql"),
            _audit_record(
                "a2", seq_offset=2, request_id="req-a", tool="rag",
                ok=False, error="retrieval failed",
            ),
            _audit_record("a3", seq_offset=3, request_id="req-b", tool="sql"),
        ])

        assert [r["id"] for r in repo.list()] == ["a3", "a2", "a1"]
        assert [r["id"] for r in repo.list(request_id="req-a")] == ["a2", "a1"]
        assert [r["id"] for r in repo.list(tool="sql")] == ["a3", "a1"]
        assert [r["id"] for r in repo.list(ok=False)] == ["a2"]
        assert [r["id"] for r in repo.list(limit=1, offset=1)] == ["a2"]

        assert repo.count() == 3
        assert repo.count(request_id="req-a") == 2
        assert repo.count(tool="sql") == 2
        assert repo.count(ok=False) == 1

        row = repo.get("a1")
        assert row is not None
        assert row["input"] == {"sql": "SELECT 1"}
        assert row["created_at"] == _ts(1)
        assert row["audit_id"] == "req-a-step1"

    def test_prune_keeps_newest_rows(self, migrated: Database) -> None:
        repo = PostgresAuditRepository(migrated)
        for i in range(5):
            repo.add_many([_audit_record(f"a{i}", seq_offset=i)])
        repo.prune(3)

        assert [r["id"] for r in repo.list()] == ["a4", "a3", "a2"]
        assert repo.get("a0") is None


@pytest.mark.integration
class TestAuditHashChain:
    def test_rows_are_chained_and_verifiable(self, migrated: Database) -> None:
        repo = PostgresAuditRepository(migrated)
        repo.add_many([_audit_record(f"c{i}", seq_offset=i) for i in range(3)])

        records = repo.chain_records()
        assert [r["id"] for r in records] == ["c0", "c1", "c2"]
        assert records[0]["prev_hash"] == "0" * 64
        assert records[1]["prev_hash"] == records[0]["record_hash"]
        assert records[2]["prev_hash"] == records[1]["record_hash"]

        result = verify_chain(records)
        assert result.ok is True
        assert result.chained == 3
        assert result.anchored is True
        assert result.head == records[-1]["record_hash"]

    def test_sql_tampering_is_detected(self, migrated: Database) -> None:
        repo = PostgresAuditRepository(migrated)
        repo.add_many([_audit_record(f"d{i}", seq_offset=i) for i in range(3)])

        with migrated.engine.begin() as connection:
            connection.execute(
                text("UPDATE audit_logs SET question = 'rewritten' WHERE id = 'd1'")
            )

        result = verify_chain(repo.chain_records())
        assert result.ok is False
        assert result.broken_at == "d1"
        assert result.reason == "record content does not match record_hash"

    def test_pruning_only_removes_the_anchor(self, migrated: Database) -> None:
        repo = PostgresAuditRepository(migrated)
        repo.add_many([_audit_record(f"e{i}", seq_offset=i) for i in range(4)])
        repo.prune(2)

        result = verify_chain(repo.chain_records())
        assert result.ok is True
        assert result.chained == 2
        assert result.anchored is False

    def test_verify_endpoint_reads_the_postgres_chain(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import audit as audit_route

        monkeypatch.setenv("AUDIT_STORE_BACKEND", "postgres")
        repo = PostgresAuditRepository(migrated)
        repo.add_many([_audit_record(f"f{i}", seq_offset=i) for i in range(2)])

        result = audit_route.verify_audit_chain()
        assert result.ok is True
        assert result.chained == 2
        assert result.legacy == 0


@pytest.mark.integration
class TestApiAuditWithPostgres:
    def test_records_survive_memory_clear_and_are_queryable(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("AUDIT_STORE_BACKEND", "postgres")

        import src.api.main as main_module
        from src.api.routes import audit as audit_route

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())

        from fastapi.testclient import TestClient

        audit_route._audit_logs.clear()
        audit_route._audit_seq = 0

        with TestClient(main_module.create_app()) as client:
            added = audit_route.record_tool_calls(
                request_id="req-audit",
                question="审计持久化",
                tool_calls=[
                    {"tool": "sql", "ok": True, "input": {"sql": "SELECT 1"},
                     "duration_ms": 2.0, "audit_id": "req-audit-step1"},
                    {"tool": "rag", "ok": False, "error": "down",
                     "input": {"query": "政策"}, "duration_ms": 0.5,
                     "audit_id": "req-audit-step2"},
                ],
            )
            assert added == 2

            # Simulate a restart: memory empty, PostgreSQL still has rows.
            audit_route._audit_logs.clear()
            audit_route._audit_seq = 0

            listing = client.get(
                "/api/audit", params={"request_id": "req-audit"},
            )
            assert listing.status_code == 200
            assert listing.headers["X-Total-Count"] == "2"
            assert [r["tool"] for r in listing.json()] == ["rag", "sql"]
            assert "input" not in listing.json()[0]

            failed = client.get("/api/audit", params={"ok": "false"})
            assert [r["tool"] for r in failed.json()] == ["rag"]

            detail_id = listing.json()[0]["id"]
            detail = client.get(f"/api/audit/{detail_id}")
            assert detail.status_code == 200
            assert detail.json()["input"] == {"query": "政策"}

    def test_database_failure_falls_back_to_memory(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import audit as audit_route

        class _BrokenRepo:
            def add_many(self, records: list[dict]) -> None:
                raise RuntimeError("database down")

            def list(self, *args, **kwargs) -> list[dict]:
                raise RuntimeError("database down")

            def count(self, *args, **kwargs) -> int:
                raise RuntimeError("database down")

            def get(self, record_id: str) -> dict | None:
                raise RuntimeError("database down")

            def prune(self, max_rows: int) -> None:
                raise RuntimeError("database down")

        audit_route._audit_logs.clear()
        audit_route._audit_seq = 0
        audit_route.record_tool_calls(
            request_id="req-mem",
            question="内存回退",
            tool_calls=[
                {"tool": "sql", "ok": True, "input": {"sql": "SELECT 1"}},
            ],
        )

        monkeypatch.setattr(audit_route, "_audit_repository", lambda: _BrokenRepo())
        response = Response()
        records = audit_route.list_audit(
            response, limit=None, offset=0, request_id=None, tool=None, ok=None,
        )
        assert [r.tool for r in records] == ["sql"]
        assert response.headers["X-Total-Count"] == "1"
        assert audit_route.get_audit(records[0].id).tool == "sql"


@pytest.mark.integration
class TestAlembicPersistenceMigration:
    def test_persistence_tables_and_columns(self, migrated: Database) -> None:
        inspector = inspect(migrated.engine)
        assert {
            "tasks", "reports", "audit_logs", "system_metadata",
            "departments", "users", "roles", "permissions",
            "role_permissions", "user_roles", "auth_sessions",
        } <= set(inspector.get_table_names())
        task_columns = {c["name"] for c in inspector.get_columns("tasks")}
        assert task_columns == {
            "id", "seq", "department_id", "question", "status", "route",
            "answer", "created_at", "completed_at", "latency_ms",
        }
        report_columns = {c["name"] for c in inspector.get_columns("reports")}
        assert report_columns == {
            "id", "seq", "department_id", "title", "question", "request_id",
            "created_at", "format", "markdown", "object_key", "content_chars",
            "evidence_count", "supported_claims", "unsupported_claims",
            "conflicts",
        }
        assert "ix_reports_request_id" in {
            i["name"] for i in inspector.get_indexes("reports")
        }
        assert "ix_reports_department_id" in {
            i["name"] for i in inspector.get_indexes("reports")
        }
        audit_columns = {c["name"] for c in inspector.get_columns("audit_logs")}
        assert audit_columns == {
            "id", "seq", "department_id", "request_id", "question", "tool",
            "ok", "error", "evidence_ref", "duration_ms", "audit_id", "input",
            "prev_hash", "record_hash", "created_at",
        }
        assert "ix_audit_logs_request_id" in {
            i["name"] for i in inspector.get_indexes("audit_logs")
        }
        assert "ix_audit_logs_department_id" in {
            i["name"] for i in inspector.get_indexes("audit_logs")
        }
        assert {c["name"] for c in inspector.get_columns("users")} == {
            "id", "username", "email", "password_hash", "display_name",
            "department_id", "status", "is_superuser", "created_at",
            "last_login_at",
        }
        assert {c["name"] for c in inspector.get_columns("auth_sessions")} == {
            "id", "user_id", "token_hash", "expires_at", "revoked_at",
            "created_at",
        }

    def test_downgrade_to_phase_1_1_and_back(
        self, migrated: Database, alembic_cfg: Config,
    ) -> None:
        command.downgrade(alembic_cfg, "0001_initial_infrastructure")
        tables = set(inspect(migrated.engine).get_table_names())
        assert "tasks" not in tables
        assert "reports" not in tables
        assert "audit_logs" not in tables
        assert "auth_sessions" not in tables
        assert "users" not in tables
        assert "system_metadata" in tables

        command.upgrade(alembic_cfg, "head")
        tables = set(inspect(migrated.engine).get_table_names())
        assert {"tasks", "reports", "audit_logs", "auth_sessions", "users"} <= tables

    def test_metadata_and_migrations_are_in_sync(
        self, migrated: Database, alembic_cfg: Config,
    ) -> None:
        command.check(alembic_cfg)


@pytest.mark.integration
class TestRepositoryQuery:
    def test_task_filters_pagination_and_count(self, migrated: Database) -> None:
        repo = PostgresTaskRepository(migrated)
        first = _task_record("t1", seq_offset=1, status="completed")
        second = _task_record("t2", seq_offset=2, status="failed")
        third = _task_record("t3", seq_offset=3, status="completed")
        third["route"] = "rag"
        for record in (first, second, third):
            repo.upsert(record)

        assert repo.count() == 3
        assert repo.count(status="completed") == 2
        assert repo.count(route="sql") == 2
        assert repo.count(status="completed", route="sql") == 1

        assert [r["id"] for r in repo.list()] == ["t3", "t2", "t1"]
        assert [r["id"] for r in repo.list(limit=1, offset=1)] == ["t2"]
        assert [r["id"] for r in repo.list(status="completed")] == ["t3", "t1"]
        assert [r["id"] for r in repo.list(route="rag")] == ["t3"]

    def test_report_filter_pagination_and_count(self, migrated: Database) -> None:
        repo = PostgresReportRepository(migrated)
        repo.upsert(_report_record("r1", seq_offset=1, request_id="req-a"))
        repo.upsert(_report_record("r2", seq_offset=2, request_id="req-b"))
        repo.upsert(_report_record("r3", seq_offset=3, request_id="req-a"))

        assert repo.count() == 3
        assert repo.count(request_id="req-a") == 2
        assert [r["id"] for r in repo.list(request_id="req-a")] == ["r3", "r1"]
        assert [r["id"] for r in repo.list(limit=1, offset=1)] == ["r2"]


@pytest.mark.integration
class TestApiQueryWithPostgres:
    def test_query_parameters_read_from_postgres(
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
            completed = tasks_route.record_task(
                question="完成的 SQL", status="completed", route="sql", answer="A",
            )
            tasks_route.record_task(
                question="失败的任务", status="failed", route="rag", answer="",
            )
            reports_route.record_run_report(
                request_id=completed.id, question="完成的 SQL", answer="A",
            )

            # Force the read path through PostgreSQL.
            tasks_route._tasks.clear()
            reports_route._reports.clear()

            completed_page = client.get(
                "/api/tasks", params={"status": "completed", "limit": 1},
            )
            assert completed_page.status_code == 200
            assert [t["id"] for t in completed_page.json()] == [completed.id]
            assert completed_page.headers["X-Total-Count"] == "1"

            all_tasks = client.get("/api/tasks")
            assert all_tasks.headers["X-Total-Count"] == "2"
            assert len(all_tasks.json()) == 2

            reports = client.get(
                "/api/reports", params={"request_id": completed.id},
            )
            assert reports.status_code == 200
            assert reports.headers["X-Total-Count"] == "1"
            assert reports.json()[0]["request_id"] == completed.id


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

            def list(self, *args, **kwargs) -> list[dict]:
                raise RuntimeError("database down")

            def count(self, *args, **kwargs) -> int:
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

        task_response = Response()
        report_response = Response()
        assert any(
            t.id == task.id
            for t in tasks_route.list_tasks(
                task_response, limit=None, offset=0, status=None, route=None,
            )
        )
        assert tasks_route.get_task(task.id).id == task.id
        assert any(
            r.id == report.id
            for r in reports_route.list_reports(
                report_response, limit=None, offset=0, request_id=None,
            )
        )
        assert reports_route._get(report.id)["id"] == report.id
