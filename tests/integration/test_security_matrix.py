"""Phase 6.6 real-PostgreSQL security acceptance matrix.

Run with a real database only (same guard as Phase 1.1)::

    $env:POSTGRES_INTEGRATION='1'
    $env:POSTGRES_ENABLED='true'
    $env:POSTGRES_HOST='127.0.0.1'
    $env:POSTGRES_PORT='55432'
    $env:POSTGRES_DB='eae_test'
    $env:POSTGRES_USER='eae'
    $env:POSTGRES_PASSWORD='<local test password>'
    python -m pytest tests/integration/test_security_matrix.py -q

The hermetic acceptance matrix lives in ``tests/unit/test_security_matrix.py``.
This file proves the same criteria against the *durable* backends:

1. **Permission matrix** — the seeded ``roles`` / ``permissions`` rows really
   grant what ``DEFAULT_ROLES`` declares, and the HTTP matrix holds with real
   bearer tokens (no dependency override);
2. **Approval cannot be bypassed** — a PostgreSQL approval row cannot be
   self-approved, approved twice, re-decided after rejection, or approved
   after expiry, and the decision survives a new queue instance;
3. **No secrets in the queue** — the persisted payload is redacted at write
   time, so a database reader cannot recover the password.

Injection and PII-output coverage is pure logic and stays in the unit matrix.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text

from src.auth.service import DEFAULT_ROLES, authenticate, ensure_user, seed_defaults
from src.core.config_loader import DatabaseSettings, get_settings
from src.db.config import build_database_url
from src.db.database import Database, reset_database
from src.db.repositories.approval_repository import PostgresApprovalRepository
from src.skills import SkillDefinition, SkillStep
from src.skills.approval_queue import (
    ApprovalConflictError,
    ApprovalExpiredError,
    ApprovalQueue,
)

if os.environ.get("POSTGRES_INTEGRATION") != "1":
    pytest.skip(
        "set POSTGRES_INTEGRATION=1 with a real PostgreSQL test database",
        allow_module_level=True,
    )

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PASSWORD = "local-integration-password"

# (method, path, required permission, status proving the guard let it through)
_MATRIX_ENDPOINTS: tuple[tuple[str, str, str, int], ...] = (
    ("GET", "/api/tasks", "tasks:read", 200),
    ("GET", "/api/tasks/missing-task", "tasks:read", 404),
    ("GET", "/api/reports", "reports:read", 200),
    ("GET", "/api/reports/missing-report", "reports:read", 404),
    ("GET", "/api/audit", "audit:read", 200),
    ("GET", "/api/audit/verify", "audit:read", 200),
    ("GET", "/api/approvals", "tasks:read", 200),
    ("GET", "/api/evaluation/runs", "tasks:read", 200),
    ("GET", "/api/evaluation/systems", "tasks:read", 200),
)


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
            f"refusing destructive security tests against non-test database "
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
        for table in (
            "skill_approvals",
            "auth_sessions",
            "user_roles",
            "role_permissions",
            "users",
            "permissions",
            "roles",
            "departments",
        ):
            connection.execute(text(f"DELETE FROM {table}"))
    return database


def _test_client(monkeypatch: pytest.MonkeyPatch, mode: str = "required") -> TestClient:
    # Environment first: ``src.api.main`` builds the module-level app at import
    # time and the fake RAG backend keeps that build offline and cheap.
    monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
    monkeypatch.setenv("EAE_AUTH_MODE", mode)
    import src.api.main as main_module

    monkeypatch.setattr(main_module, "_create_employee", lambda: object())
    return TestClient(main_module.create_app())


def _login(client: TestClient, username: str) -> dict[str, str]:
    response = client.post(
        "/api/auth/login", json={"username": username, "password": _PASSWORD},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.integration
class TestSeededPermissionMatrix:
    def test_database_seed_matches_declared_roles(self, migrated: Database) -> None:
        seed_defaults()
        for role in sorted(DEFAULT_ROLES):
            username = f"{role}-seed"
            ensure_user(username, _PASSWORD, roles=[role])
            user = authenticate(username, _PASSWORD)
            assert user is not None
            assert user["roles"] == [role]
            assert set(user["permissions"]) == set(DEFAULT_ROLES[role][2]), role
            assert user["is_superuser"] is False

    def test_http_matrix_holds_with_real_tokens(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_defaults()
        for role in sorted(DEFAULT_ROLES):
            ensure_user(f"{role}-api", _PASSWORD, roles=[role])

        with _test_client(monkeypatch) as client:
            for role in sorted(DEFAULT_ROLES):
                granted = set(DEFAULT_ROLES[role][2])
                headers = _login(client, f"{role}-api")
                for method, path, permission, allowed_status in _MATRIX_ENDPOINTS:
                    call = client.get if method == "GET" else client.post
                    response = call(path, headers=headers)
                    if permission in granted:
                        assert response.status_code == allowed_status, (
                            role, path, response.text,
                        )
                    else:
                        assert response.status_code == 403, (role, path, response.text)
                        assert permission in response.json()["detail"]

    def test_anonymous_is_rejected_before_the_permission_check(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_defaults()
        with _test_client(monkeypatch) as client:
            for method, path, _permission, _status in _MATRIX_ENDPOINTS:
                call = client.get if method == "GET" else client.post
                response = call(path)
                assert response.status_code == 401, (path, response.text)
                assert response.headers.get("www-authenticate") == "Bearer"


def _skill() -> SkillDefinition:
    return SkillDefinition(
        name="security_pg",
        version="1.0.0",
        description="security matrix PostgreSQL demo",
        status="published",
        input_schema={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        },
        steps=[
            SkillStep(
                id="send",
                capability="email.send",
                risk_level="high",
                input={"text": {"$input": "text"}},
            )
        ],
    )


def _queue(
    database: Database, *, expiry_seconds: int = 3600,
) -> ApprovalQueue:
    return ApprovalQueue(
        PostgresApprovalRepository(database),
        four_eyes=True,
        expiry_seconds=expiry_seconds,
    )


def _request(queue: ApprovalQueue) -> dict[str, Any]:
    skill = _skill()
    return queue.request(
        run_id="pg-run-1",
        skill=skill,
        step=skill.steps[0],
        inputs={"text": "hello", "password": "hunter2", "api_key": "sk-live-1"},
        user={"username": "alice"},
    )


@pytest.mark.integration
class TestApprovalCannotBeBypassedWithPostgres:
    def test_self_approval_and_double_decide_are_rejected(
        self, migrated: Database,
    ) -> None:
        queue = _queue(migrated)
        record = _request(queue)

        with pytest.raises(ApprovalConflictError):
            queue.decide(record["id"], status="approved", decided_by="alice")

        approved = queue.decide(record["id"], status="approved", decided_by="boss")
        assert approved["status"] == "approved"

        with pytest.raises(ApprovalConflictError):
            queue.decide(record["id"], status="approved", decided_by="boss")
        with pytest.raises(ApprovalConflictError):
            queue.decide(record["id"], status="rejected", decided_by="boss")

        # A fresh queue over the same repository sees the durable decision.
        reopened = _queue(migrated).get(record["id"])
        assert reopened["status"] == "approved"
        assert reopened["decided_by"] == "boss"

    def test_rejected_approval_cannot_become_approved(
        self, migrated: Database,
    ) -> None:
        queue = _queue(migrated)
        record = _request(queue)
        queue.decide(record["id"], status="rejected", decided_by="boss")

        with pytest.raises(ApprovalConflictError):
            queue.decide(record["id"], status="approved", decided_by="boss")
        assert queue.get(record["id"])["status"] == "rejected"

    def test_expired_approval_cannot_be_decided(self, migrated: Database) -> None:
        queue = _queue(migrated, expiry_seconds=1)
        record = _request(queue)

        # Force the stored deadline into the past, as a slow reviewer would.
        with migrated.engine.begin() as connection:
            connection.execute(
                text("UPDATE skill_approvals SET expires_at = now() - interval '1 minute' "
                     "WHERE id = :id"),
                {"id": record["id"]},
            )

        with pytest.raises(ApprovalExpiredError):
            queue.decide(record["id"], status="approved", decided_by="boss")
        assert queue.get(record["id"])["status"] == "expired"

    def test_persisted_payload_is_redacted(self, migrated: Database) -> None:
        queue = _queue(migrated)
        record = _request(queue)

        with migrated.engine.begin() as connection:
            payload = connection.execute(
                text("SELECT payload FROM skill_approvals WHERE id = :id"),
                {"id": record["id"]},
            ).scalar_one()

        assert "hunter2" not in payload
        assert "sk-live-1" not in payload
        assert "hunter2" not in repr(record)
        assert record["payload"]["inputs"]["password"] == "***"
