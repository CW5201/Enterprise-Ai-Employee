"""Phase 1.1 real-PostgreSQL integration tests.

Run with a real database only::

    $env:POSTGRES_INTEGRATION='1'
    $env:POSTGRES_ENABLED='true'
    $env:POSTGRES_HOST='127.0.0.1'
    $env:POSTGRES_PORT='55432'
    $env:POSTGRES_DB='eae_test'
    $env:POSTGRES_USER='eae'
    $env:POSTGRES_PASSWORD='<local test password>'
    python -m pytest tests/integration/test_postgres_infra.py -q

The suite refuses to touch a database whose name does not end in ``_test``.
It is skipped entirely unless ``POSTGRES_INTEGRATION=1``; when the flag is set
but the database is unreachable, the tests fail honestly (no SQLite/mock
substitute is described as a real database acceptance).
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from src.core.config_loader import DatabaseSettings, get_settings
from src.core.exceptions import RetrievalError
from src.db.config import build_database_url
from src.db.database import Database, reset_database
from src.db.models import SystemMetadata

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
            f"refusing destructive migration tests against non-test database "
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
    return database


@pytest.mark.integration
class TestConnection:
    def test_connection_success(self, database: Database) -> None:
        health = database.health_check()
        assert health["ok"] is True
        assert health["configured"] is True
        assert health["status"] == "ok"
        assert health["latency_ms"] >= 0
        assert health["driver"] == "psycopg"

    def test_connection_failure_is_reported_not_raised(
        self, db_settings: DatabaseSettings,
    ) -> None:
        # A real connection attempt to a closed port (not a mock).
        bad = replace(db_settings, host="127.0.0.1", port=1, connect_timeout_seconds=1)
        db = Database(bad)
        try:
            health = db.health_check()
        finally:
            db.dispose()
        assert health["ok"] is False
        assert health["configured"] is True
        assert health["status"] == "error"
        assert health["error"]
        assert (db_settings.password or "\x00") not in health["error"]


@pytest.mark.integration
class TestSessionLifecycle:
    def test_session_scope_closes_session(self, migrated: Database) -> None:
        with migrated.session_scope() as session:
            assert session.execute(text("SELECT 1")).scalar_one() == 1
            assert session.in_transaction() is True
        # ``close()`` ends the transaction and returns the DBAPI connection to
        # the pool, so the pool must have no checked-out connection afterwards.
        assert session.in_transaction() is False
        assert migrated.engine.pool.checkedout() == 0

    def test_commit_persists(self, migrated: Database) -> None:
        with migrated.session_scope() as session:
            session.add(SystemMetadata(key="commit-test", value="ok"))

        with migrated.session_scope() as session:
            row = session.get(SystemMetadata, "commit-test")
            assert row is not None
            assert row.value == "ok"

    def test_rollback_on_exception(self, migrated: Database) -> None:
        with pytest.raises(RuntimeError, match="boom"), migrated.session_scope() as session:
            session.add(SystemMetadata(key="rollback-test", value="no"))
            raise RuntimeError("boom")

        with migrated.session_scope() as session:
            assert session.get(SystemMetadata, "rollback-test") is None


@pytest.mark.integration
class TestAlembicMigrations:
    def test_upgrade_creates_baseline_and_is_repeatable(
        self, migrated: Database, alembic_cfg: Config,
    ) -> None:
        # ``migrated`` already upgraded once; a second upgrade must be a no-op.
        command.upgrade(alembic_cfg, "head")

        inspector = inspect(migrated.engine)
        assert "system_metadata" in inspector.get_table_names()
        columns = {c["name"] for c in inspector.get_columns("system_metadata")}
        assert columns == {"key", "value", "updated_at"}

        from alembic.script import ScriptDirectory

        head = ScriptDirectory.from_config(alembic_cfg).get_current_head()
        with migrated.engine.connect() as connection:
            revisions = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalars().all()
            assert revisions == [head]

    def test_metadata_and_migration_are_in_sync(
        self, migrated: Database, alembic_cfg: Config,
    ) -> None:
        # Raises AutogenerateDiffsDetected if the model and schema diverge.
        command.check(alembic_cfg)

    def test_downgrade_removes_baseline(
        self, database: Database, alembic_cfg: Config,
    ) -> None:
        command.upgrade(alembic_cfg, "head")
        command.downgrade(alembic_cfg, "base")

        assert "system_metadata" not in inspect(database.engine).get_table_names()

        # Restore head so a later test / rerun starts from a migrated DB.
        command.upgrade(alembic_cfg, "head")


@pytest.mark.integration
class TestHealthEndpoint:
    def test_health_includes_postgres_and_keeps_existing_fields(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Choose the in-memory retrieval backend *before* src.api.main is
        # imported: module import runs ``app = create_app()`` which builds the
        # employee, and we do not want a Milvus connection attempt here.
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")

        import src.api.main as main_module
        import src.core.embedder as embedder_module
        import src.core.vector_store as vector_module

        # Keep the test focused on the real PostgreSQL check: the pipeline
        # employee, embedding model and Milvus are not under test here.
        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        monkeypatch.setattr(
            embedder_module,
            "create_embedder",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                embedder_module.EmbeddingUnavailableError("disabled in test")
            ),
        )
        monkeypatch.setattr(
            vector_module,
            "create_vector_store",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                RetrievalError("offline in test", details={"uri": "test"})
            ),
        )

        from fastapi.testclient import TestClient

        with TestClient(main_module.create_app()) as client:
            response = client.get("/health")

        assert response.status_code == 200
        body = response.json()
        assert {
            "status", "llm", "embedding", "milvus", "milvus_details",
            "database", "postgres", "postgres_details",
        } <= set(body)
        assert body["postgres"] == "ok"
        assert body["postgres_details"]["ok"] is True
        assert body["postgres_details"]["driver"] == "psycopg"
        assert body["postgres_details"]["database"].endswith("_test")
        assert body["status"] == "ok"
