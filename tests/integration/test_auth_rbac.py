"""Phase 1.6 real-PostgreSQL auth / RBAC tests.

Run with a real database only (same guard as Phase 1.1)::

    $env:POSTGRES_INTEGRATION='1'
    $env:POSTGRES_ENABLED='true'
    $env:POSTGRES_HOST='127.0.0.1'
    $env:POSTGRES_PORT='55432'
    $env:POSTGRES_DB='eae_test'
    $env:POSTGRES_USER='eae'
    $env:POSTGRES_PASSWORD='<local test password>'
    python -m pytest tests/integration/test_auth_rbac.py -q

The suite refuses to touch a database whose name does not end in ``_test``.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text

from src.auth.security import hash_token, verify_password
from src.auth.service import (
    authenticate,
    create_session,
    ensure_user,
    refresh_session,
    resolve_token,
    revoke_token,
    seed_defaults,
)
from src.core.config_loader import DatabaseSettings, get_settings
from src.db.config import build_database_url
from src.db.database import Database, reset_database
from src.db.models import AuthSessionRecord, UserRecord

if os.environ.get("POSTGRES_INTEGRATION") != "1":
    pytest.skip(
        "set POSTGRES_INTEGRATION=1 with a real PostgreSQL test database",
        allow_module_level=True,
    )

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PASSWORD = "local-integration-password"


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
            f"refusing destructive auth tests against non-test database "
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
        connection.execute(text("DELETE FROM system_metadata"))
    _clean_auth_rows(database)
    return database


def _clean_auth_rows(database: Database) -> None:
    with database.engine.begin() as connection:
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


def _test_client(monkeypatch: pytest.MonkeyPatch, mode: str = "off") -> TestClient:
    monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
    monkeypatch.setenv("EAE_AUTH_MODE", mode)
    import src.api.main as main_module

    monkeypatch.setattr(main_module, "_create_employee", lambda: object())
    return TestClient(main_module.create_app())


@pytest.mark.integration
class TestAuthMigration:
    def test_tables_columns_and_indexes(self, migrated: Database) -> None:
        inspector = inspect(migrated.engine)
        tables = set(inspector.get_table_names())
        assert {
            "departments", "users", "roles", "permissions",
            "role_permissions", "user_roles", "auth_sessions",
        } <= tables

        assert {c["name"] for c in inspector.get_columns("departments")} == {
            "id", "code", "name", "parent_id", "path", "created_at",
        }
        assert {c["name"] for c in inspector.get_columns("users")} == {
            "id", "username", "email", "password_hash", "display_name",
            "department_id", "status", "is_superuser", "created_at",
            "last_login_at",
        }
        assert {c["name"] for c in inspector.get_columns("roles")} == {
            "id", "code", "name", "description", "is_system",
        }
        assert {c["name"] for c in inspector.get_columns("permissions")} == {
            "id", "code", "resource", "action", "description",
        }
        assert {c["name"] for c in inspector.get_columns("role_permissions")} == {
            "role_id", "permission_id",
        }
        assert {c["name"] for c in inspector.get_columns("user_roles")} == {
            "user_id", "role_id",
        }
        assert {c["name"] for c in inspector.get_columns("auth_sessions")} == {
            "id", "user_id", "token_hash", "expires_at", "revoked_at",
            "created_at",
        }
        assert "ix_auth_sessions_user_id" in {
            i["name"] for i in inspector.get_indexes("auth_sessions")
        }
        uniques = {
            tuple(sorted(u["column_names"]))
            for u in inspector.get_unique_constraints("auth_sessions")
        }
        assert ("token_hash",) in uniques

    def test_downgrade_removes_auth_tables_and_back(
        self, migrated: Database, alembic_cfg: Config,
    ) -> None:
        command.downgrade(alembic_cfg, "0003_tool_audit_persistence")
        tables = set(inspect(migrated.engine).get_table_names())
        assert "auth_sessions" not in tables
        assert "users" not in tables
        assert "audit_logs" in tables

        command.upgrade(alembic_cfg, "head")
        tables = set(inspect(migrated.engine).get_table_names())
        assert {"auth_sessions", "users", "roles", "permissions"} <= tables


@pytest.mark.integration
class TestSeedAndUsers:
    def test_seed_is_idempotent_and_creates_admin(self, migrated: Database) -> None:
        first = seed_defaults(
            admin_username="admin",
            admin_password=_PASSWORD,
            admin_email="admin@example.com",
        )
        assert first == {"permissions": 5, "roles": 3, "admin_created": 1}
        second = seed_defaults(
            admin_username="admin",
            admin_password="ignored-on-update",
        )
        assert second["permissions"] == 5
        assert second["roles"] == 3
        assert second["admin_created"] == 1

        with migrated.session_scope() as session:
            users = session.scalars(
                select(UserRecord).where(UserRecord.username == "admin")
            ).all()
            assert len(users) == 1
            assert users[0].is_superuser is True
            assert _PASSWORD not in users[0].password_hash
            assert verify_password(_PASSWORD, users[0].password_hash)

    def test_ensure_user_assigns_roles_and_is_idempotent(
        self, migrated: Database,
    ) -> None:
        seed_defaults()
        projection = ensure_user(
            "auditor1", _PASSWORD, roles=["auditor"],
            email="auditor1@example.com", display_name="Auditor One",
        )
        assert projection["roles"] == ["auditor"]
        assert set(projection["permissions"]) == {
            "tasks:read", "reports:read", "audit:read",
        }

        again = ensure_user("auditor1", _PASSWORD, roles=["auditor"])
        assert again["id"] == projection["id"]
        assert again["roles"] == ["auditor"]

    def test_authenticate_success_failure_and_disabled(
        self, migrated: Database,
    ) -> None:
        ensure_user("alice", _PASSWORD, roles=["employee"])
        assert authenticate("alice", _PASSWORD) is not None
        assert authenticate("alice", "wrong") is None
        assert authenticate("missing", _PASSWORD) is None

        with migrated.session_scope() as session:
            user = session.scalar(
                select(UserRecord).where(UserRecord.username == "alice")
            )
            user.status = "disabled"
        assert authenticate("alice", _PASSWORD) is None


@pytest.mark.integration
class TestSessions:
    def test_create_resolve_revoke_and_refresh(self, migrated: Database) -> None:
        overall = seed_defaults()
        assert overall["roles"] == 3
        user = ensure_user("bob", _PASSWORD, roles=["employee"])

        token, expires_at = create_session(user["id"], 30)
        assert expires_at > datetime.now(UTC)
        assert resolve_token(token)["username"] == "bob"
        assert resolve_token("not-a-token") is None

        with migrated.session_scope() as session:
            row = session.scalar(
                select(AuthSessionRecord).where(
                    AuthSessionRecord.token_hash == hash_token(token)
                )
            )
            assert row is not None
            assert row.token_hash != token
            assert row.user_id == user["id"]

        rotated = refresh_session(token, 30)
        assert rotated is not None
        new_token, rotated_user, _ = rotated
        assert new_token != token
        assert rotated_user["username"] == "bob"
        assert resolve_token(token) is None
        assert resolve_token(new_token) is not None

        assert revoke_token(new_token) is True
        assert resolve_token(new_token) is None
        assert revoke_token(new_token) is False

    def test_expired_token_is_rejected(self, migrated: Database) -> None:
        seed_defaults()
        user = ensure_user("carol", _PASSWORD, roles=["employee"])
        token, _ = create_session(user["id"], 30)

        with migrated.session_scope() as session:
            row = session.scalar(
                select(AuthSessionRecord).where(
                    AuthSessionRecord.token_hash == hash_token(token)
                )
            )
            row.expires_at = datetime.now(UTC) - timedelta(minutes=1)

        assert resolve_token(token) is None

    def test_revoke_user_sessions(self, migrated: Database) -> None:
        from src.auth.service import revoke_user_sessions

        seed_defaults()
        user = ensure_user("dave", _PASSWORD, roles=["employee"])
        first, _ = create_session(user["id"], 30)
        second, _ = create_session(user["id"], 30)
        assert revoke_user_sessions(user["id"]) == 2
        assert resolve_token(first) is None
        assert resolve_token(second) is None


@pytest.mark.integration
class TestApiAuthFlow:
    def test_login_me_refresh_logout(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_defaults(
            admin_username="admin",
            admin_password=_PASSWORD,
            admin_email="admin@example.com",
        )
        with _test_client(monkeypatch, mode="off") as client:
            login = client.post(
                "/api/auth/login",
                json={"username": "admin", "password": _PASSWORD},
            )
            assert login.status_code == 200, login.text
            token = login.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            me = client.get("/api/auth/me", headers=headers)
            assert me.status_code == 200
            assert me.json()["username"] == "admin"
            assert me.json()["is_superuser"] is True

            # Superuser bypasses the audit:read permission check.
            assert client.get("/api/audit", headers=headers).status_code == 200

            refreshed = client.post("/api/auth/refresh", headers=headers)
            assert refreshed.status_code == 200
            new_token = refreshed.json()["access_token"]
            assert new_token != token

            assert client.get(
                "/api/auth/me", headers={"Authorization": f"Bearer {token}"},
            ).status_code == 401

            logout = client.post(
                "/api/auth/logout",
                headers={"Authorization": f"Bearer {new_token}"},
            )
            assert logout.status_code == 200
            assert logout.json()["revoked"] is True
            assert client.get(
                "/api/auth/me",
                headers={"Authorization": f"Bearer {new_token}"},
            ).status_code == 401

    def test_audit_permission_enforced_for_non_admin(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_defaults()
        ensure_user("employee1", _PASSWORD, roles=["employee"])
        with _test_client(monkeypatch, mode="optional") as client:
            login = client.post(
                "/api/auth/login",
                json={"username": "employee1", "password": _PASSWORD},
            )
            assert login.status_code == 200
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            assert client.get("/api/tasks", headers=headers).status_code == 200
            assert client.get("/api/audit", headers=headers).status_code == 403

    def test_required_mode_rejects_anonymous_and_accepts_token(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_defaults()
        ensure_user("auditor1", _PASSWORD, roles=["auditor"])
        with _test_client(monkeypatch, mode="required") as client:
            assert client.get("/api/tasks").status_code == 401
            assert client.get("/api/audit").status_code == 401

            login = client.post(
                "/api/auth/login",
                json={"username": "auditor1", "password": _PASSWORD},
            )
            assert login.status_code == 200
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            assert client.get("/api/tasks", headers=headers).status_code == 200
            assert client.get("/api/audit", headers=headers).status_code == 200

    def test_invalid_login_and_unknown_user(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_defaults()
        with _test_client(monkeypatch) as client:
            bad = client.post(
                "/api/auth/login",
                json={"username": "nobody", "password": "wrong"},
            )
            assert bad.status_code == 401
            assert bad.json()["detail"] == "invalid username or password"

            unknown = client.post(
                "/api/auth/refresh",
                headers={"Authorization": "Bearer unknown"},
            )
            assert unknown.status_code == 401


@pytest.mark.integration
class TestAuthHelpers:
    def test_bearer_token_header_parsing(self) -> None:
        from src.auth.dependencies import bearer_token

        assert bearer_token("Bearer abc") == "abc"
        assert bearer_token("bearer abc") == "abc"
        assert bearer_token("Basic abc") is None
        assert bearer_token(None) is None

    def test_department_path_created_by_ensure_user(self, migrated: Database) -> None:
        from sqlalchemy import select

        from src.db.models import DepartmentRecord

        seed_defaults()
        user = ensure_user(
            "dept-user", _PASSWORD, roles=["employee"],
            department_code="finance",
        )
        with migrated.session_scope() as session:
            department = session.scalar(
                select(DepartmentRecord).where(DepartmentRecord.code == "finance")
            )
            assert department is not None
            assert department.path == "/finance"
            assert user["department_id"] == department.id

    def test_uuid_identifiers_are_strings(self, migrated: Database) -> None:
        seed_defaults()
        user = ensure_user("uuid-user", _PASSWORD, roles=["employee"])
        assert str(uuid.UUID(user["id"])) == user["id"]
