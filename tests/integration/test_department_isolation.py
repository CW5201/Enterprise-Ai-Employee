"""Phase 1.8 real-PostgreSQL department-isolation tests.

Run with a real database only (same guard as Phase 1.1)::

    $env:POSTGRES_INTEGRATION='1'
    $env:POSTGRES_ENABLED='true'
    $env:POSTGRES_HOST='127.0.0.1'
    $env:POSTGRES_PORT='55432'
    $env:POSTGRES_DB='eae_test'
    $env:POSTGRES_USER='eae'
    $env:POSTGRES_PASSWORD='<local test password>'
    python -m pytest tests/integration/test_department_isolation.py -q

The suite refuses to touch a database whose name does not end in ``_test``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from src.auth.service import ensure_department, ensure_user, seed_defaults
from src.core.config_loader import DatabaseSettings, get_settings
from src.db.config import build_database_url
from src.db.database import Database, reset_database
from src.db.models import TaskRecord
from src.db.repositories.audit_repository import PostgresAuditRepository
from src.db.repositories.report_repository import PostgresReportRepository
from src.db.repositories.task_repository import PostgresTaskRepository

if os.environ.get("POSTGRES_INTEGRATION") != "1":
    pytest.skip(
        "set POSTGRES_INTEGRATION=1 with a real PostgreSQL test database",
        allow_module_level=True,
    )

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PASSWORD = "local-integration-password"
_TIMESTAMP = "2026-12-08T10:00:00Z"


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
            f"refusing destructive department tests against non-test database "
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
    _clean_rows(database)
    return database


def _clean_rows(database: Database) -> None:
    with database.engine.begin() as connection:
        for table in ("audit_logs", "reports", "tasks", "system_metadata"):
            connection.execute(text(f"DELETE FROM {table}"))
        for table in (
            "auth_sessions",
            "user_roles",
            "role_permissions",
            "users",
            "permissions",
            "roles",
            "departments",
        ):
            connection.execute(text(f"DELETE FROM {table}"))


def _task_record(task_id: str, *, department_id: str | None) -> dict[str, Any]:
    return {
        "id": task_id,
        "department_id": department_id,
        "question": f"question {task_id}",
        "status": "completed",
        "route": "sql",
        "answer": "answer",
        "created_at": _TIMESTAMP,
        "completed_at": _TIMESTAMP,
        "latency_ms": 1.5,
    }


def _report_record(report_id: str, *, department_id: str | None) -> dict[str, Any]:
    return {
        "id": report_id,
        "department_id": department_id,
        "title": f"report {report_id}",
        "question": f"question {report_id}",
        "request_id": f"req-{report_id}",
        "created_at": _TIMESTAMP,
        "format": "markdown",
        "markdown": "# body",
        "object_key": None,
        "content_chars": 6,
        "evidence_count": 0,
        "supported_claims": 0,
        "unsupported_claims": 0,
        "conflicts": 0,
    }


def _audit_record(
    audit_id: str, *, request_id: str, department_id: str | None,
) -> dict[str, Any]:
    return {
        "id": audit_id,
        "department_id": department_id,
        "request_id": request_id,
        "question": "audit question",
        "tool": "sql",
        "ok": True,
        "error": None,
        "evidence_ref": None,
        "duration_ms": 1.0,
        "audit_id": audit_id,
        "input": {"sql": "SELECT 1"},
        "created_at": _TIMESTAMP,
    }


@pytest.mark.integration
class TestDepartmentMigration:
    def test_columns_indexes_and_downgrade(
        self, migrated: Database, alembic_cfg: Config,
    ) -> None:
        inspector = inspect(migrated.engine)
        for table in ("tasks", "reports", "audit_logs"):
            columns = {c["name"] for c in inspector.get_columns(table)}
            assert "department_id" in columns
            assert f"ix_{table}_department_id" in {
                i["name"] for i in inspector.get_indexes(table)
            }

        command.downgrade(alembic_cfg, "0005_report_object_storage")
        inspector = inspect(migrated.engine)
        for table in ("tasks", "reports", "audit_logs"):
            assert "department_id" not in {
                c["name"] for c in inspector.get_columns(table)
            }
        assert "object_key" in {
            c["name"] for c in inspector.get_columns("reports")
        }

        command.upgrade(alembic_cfg, "head")
        inspector = inspect(migrated.engine)
        for table in ("tasks", "reports", "audit_logs"):
            assert "department_id" in {
                c["name"] for c in inspector.get_columns(table)
            }


@pytest.mark.integration
class TestRepositoryIsolation:
    def test_task_repository_filters_by_department(
        self, migrated: Database,
    ) -> None:
        dept_a = ensure_department("dept-a", "Dept A")
        dept_b = ensure_department("dept-b", "Dept B")
        repo = PostgresTaskRepository(migrated)
        repo.upsert(_task_record("task-a", department_id=dept_a))
        repo.upsert(_task_record("task-b", department_id=dept_b))
        repo.upsert(_task_record("task-none", department_id=None))

        scoped_a = repo.list(department_id=dept_a, department_scoped=True)
        assert [row["id"] for row in scoped_a] == ["task-a"]
        assert repo.count(department_id=dept_a, department_scoped=True) == 1

        scoped_none = repo.list(department_id=None, department_scoped=True)
        assert [row["id"] for row in scoped_none] == ["task-none"]

        unscoped = repo.list()
        assert {row["id"] for row in unscoped} == {
            "task-a", "task-b", "task-none",
        }
        assert unscoped[0]["department_id"] in {dept_a, dept_b, None}

    def test_report_and_audit_repositories_filter_by_department(
        self, migrated: Database,
    ) -> None:
        dept_a = ensure_department("dept-a", "Dept A")
        dept_b = ensure_department("dept-b", "Dept B")
        reports = PostgresReportRepository(migrated)
        reports.upsert(_report_record("report-a", department_id=dept_a))
        reports.upsert(_report_record("report-b", department_id=dept_b))
        assert [
            row["id"]
            for row in reports.list(
                department_id=dept_a, department_scoped=True,
            )
        ] == ["report-a"]
        assert reports.count(
            department_id=dept_b, department_scoped=True,
        ) == 1

        audits = PostgresAuditRepository(migrated)
        audits.add_many([
            _audit_record("audit-a", request_id="req-a", department_id=dept_a),
            _audit_record("audit-b", request_id="req-b", department_id=dept_b),
        ])
        assert [
            row["id"]
            for row in audits.list(
                department_id=dept_b, department_scoped=True,
            )
        ] == ["audit-b"]
        assert audits.count(
            department_id=dept_a, department_scoped=True,
        ) == 1


def _test_client(
    monkeypatch: pytest.MonkeyPatch, mode: str = "optional",
) -> TestClient:
    monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
    monkeypatch.setenv("EAE_AUTH_MODE", mode)
    import src.api.main as main_module

    monkeypatch.setattr(main_module, "_create_employee", lambda: object())
    return TestClient(main_module.create_app())


def _login(client: TestClient, username: str, password: str) -> dict[str, str]:
    response = client.post(
        "/api/auth/login", json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.integration
class TestApiIsolation:
    def test_tasks_reports_and_audit_are_department_scoped(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_defaults(
            admin_username="admin",
            admin_password=_PASSWORD,
            admin_email="admin@example.com",
        )
        alice = ensure_user(
            "alice", _PASSWORD, roles=["employee"], department_code="dept-alpha",
        )
        bob = ensure_user(
            "bob", _PASSWORD, roles=["employee"], department_code="dept-beta",
        )
        auditor = ensure_user(
            "auditor-a", _PASSWORD, roles=["auditor"],
            department_code="dept-alpha",
        )
        departments = {
            "alpha": alice["department_id"],
            "beta": bob["department_id"],
        }
        assert departments["alpha"] and departments["beta"]
        assert auditor["department_id"] == departments["alpha"]

        monkeypatch.setenv("TASK_STORE_BACKEND", "postgres")
        monkeypatch.setenv("REPORT_STORE_BACKEND", "postgres")
        monkeypatch.setenv("AUDIT_STORE_BACKEND", "postgres")

        from src.api.routes import audit as audit_route
        from src.api.routes import reports as reports_route
        from src.api.routes import tasks as tasks_route

        tasks_route._tasks.clear()
        reports_route._reports.clear()
        audit_route._audit_logs.clear()

        task_a = tasks_route.record_task(
            question="A 任务", status="completed",
            department_id=departments["alpha"],
        )
        task_b = tasks_route.record_task(
            question="B 任务", status="completed",
            department_id=departments["beta"],
        )
        report_a = reports_route.record_run_report(
            request_id="req-a", question="A 报告", answer="答案 A",
            department_id=departments["alpha"],
        )
        report_b = reports_route.record_run_report(
            request_id="req-b", question="B 报告", answer="答案 B",
            department_id=departments["beta"],
        )
        audit_route.record_tool_calls(
            request_id="req-a", question="A 审计",
            tool_calls=[{"tool": "sql", "ok": True}],
            department_id=departments["alpha"],
        )
        audit_route.record_tool_calls(
            request_id="req-b", question="B 审计",
            tool_calls=[{"tool": "rag", "ok": True}],
            department_id=departments["beta"],
        )

        with _test_client(monkeypatch) as client:
            alice_headers = _login(client, "alice", _PASSWORD)
            listed_tasks = client.get("/api/tasks", headers=alice_headers)
            assert listed_tasks.status_code == 200
            assert [t["id"] for t in listed_tasks.json()] == [task_a.id]
            assert listed_tasks.headers["X-Total-Count"] == "1"
            assert client.get(
                f"/api/tasks/{task_b.id}", headers=alice_headers,
            ).status_code == 403

            listed_reports = client.get("/api/reports", headers=alice_headers)
            assert [r["id"] for r in listed_reports.json()] == [report_a.id]
            assert client.get(
                f"/api/reports/{report_b.id}", headers=alice_headers,
            ).status_code == 403
            assert client.get(
                f"/api/reports/{report_b.id}/download", headers=alice_headers,
            ).status_code == 403

            # employee has no audit:read; the role check fires before scoping.
            assert client.get(
                "/api/audit", headers=alice_headers,
            ).status_code == 403

            auditor_headers = _login(client, "auditor-a", _PASSWORD)
            listed_audit = client.get("/api/audit", headers=auditor_headers)
            assert listed_audit.status_code == 200
            assert [a["request_id"] for a in listed_audit.json()] == ["req-a"]
            beta_audit = next(
                row for row in audit_route.list_audit(
                    __import__("fastapi").Response(), limit=None, offset=0,
                    request_id=None, tool=None, ok=None,
                )
                if row.request_id == "req-b"
            )
            assert client.get(
                f"/api/audit/{beta_audit.id}", headers=auditor_headers,
            ).status_code == 403

            admin_headers = _login(client, "admin", _PASSWORD)
            all_tasks = client.get("/api/tasks", headers=admin_headers)
            assert {t["id"] for t in all_tasks.json()} == {
                task_a.id, task_b.id,
            }
            assert client.get(
                f"/api/tasks/{task_b.id}", headers=admin_headers,
            ).status_code == 200

    def test_post_task_stamps_department_in_postgres(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_defaults()
        alice = ensure_user(
            "alice-write", _PASSWORD, roles=["employee"],
            department_code="dept-write",
        )
        assert alice["department_id"]

        monkeypatch.setenv("TASK_STORE_BACKEND", "postgres")
        import src.api.routes.chat as chat_route

        def _fake_chat(
            request: Any, body: Any, user: Any = None,
        ) -> dict[str, Any]:
            return {
                "answer": "ok", "route": "sql", "intent": "query",
                "latency": {"total_ms": 2.0}, "status": "completed",
                "request_id": body.request_id or "",
            }

        monkeypatch.setattr(chat_route, "chat", _fake_chat)
        with _test_client(monkeypatch) as client:
            headers = _login(client, "alice-write", _PASSWORD)
            response = client.post(
                "/api/tasks", json={"question": "写入部门"}, headers=headers,
            )
            assert response.status_code == 201, response.text
            task_id = response.json()["id"]

        with migrated.session_scope() as session:
            row = session.get(TaskRecord, task_id)
            assert row is not None
            assert row.department_id == alice["department_id"]
