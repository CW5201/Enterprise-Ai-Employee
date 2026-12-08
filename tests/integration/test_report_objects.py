"""Phase 1.7 real-PostgreSQL tests for report object metadata.

The object body itself is served by MinIO, which could not be pulled in this
environment.  These tests use a fake object store while exercising the real
PostgreSQL ``reports.object_key`` column, restart-style reads and the Markdown
fallback.  A separate live-MinIO test is gated behind ``MINIO_INTEGRATION=1``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from src.core.config_loader import DatabaseSettings, get_settings
from src.db.config import build_database_url
from src.db.database import Database, reset_database
from src.storage.object_store import report_object_key

if os.environ.get("POSTGRES_INTEGRATION") != "1":
    pytest.skip(
        "set POSTGRES_INTEGRATION=1 with a real PostgreSQL test database",
        allow_module_level=True,
    )

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


class _FakeStore:
    def __init__(self) -> None:
        self.objects: dict[str, str] = {}

    def put_report(self, report_id: str, markdown: str) -> str:
        key = report_object_key(report_id)
        self.objects[key] = markdown
        return key

    def get_report(self, object_key: str) -> str | None:
        return self.objects.get(object_key)

    def health(self) -> dict[str, Any]:
        return {"ok": True, "configured": True, "bucket": "fake"}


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
            f"refusing destructive report-object tests against non-test "
            f"database {database_name!r}; use a name ending in '_test'"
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
        connection.execute(text("DELETE FROM reports"))
    return database


@pytest.mark.integration
class TestReportObjectMigration:
    def test_object_key_column_and_downgrade(
        self, migrated: Database, alembic_cfg: Config,
    ) -> None:
        columns = {c["name"] for c in inspect(migrated.engine).get_columns("reports")}
        assert "object_key" in columns

        command.downgrade(alembic_cfg, "0004_auth_rbac_foundation")
        columns = {c["name"] for c in inspect(migrated.engine).get_columns("reports")}
        assert "object_key" not in columns
        assert "markdown" in columns

        command.upgrade(alembic_cfg, "head")
        columns = {c["name"] for c in inspect(migrated.engine).get_columns("reports")}
        assert "object_key" in columns


@pytest.mark.integration
class TestReportObjectRoute:
    def test_upload_key_persists_and_restart_download_uses_object(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import reports as reports_route

        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("REPORT_STORE_BACKEND", "postgres")
        store = _FakeStore()
        monkeypatch.setattr(reports_route, "_object_store", lambda: store)
        reports_route._reports.clear()
        reports_route._reports_seq = 0

        summary = reports_route.record_run_report(
            request_id="req-minio", question="对象持久化", answer="答案 X",
        )
        key = report_object_key(summary.id)
        assert store.objects[key]
        assert reports_route._reports[summary.id]["object_key"] == key

        # Simulate a restart: memory empty, PostgreSQL + MinIO still hold data.
        reports_route._reports.clear()
        detail = reports_route.get_report(summary.id)
        assert detail.markdown == store.objects[key]

        download = reports_route.download_report(summary.id)
        assert download.body.decode("utf-8") == store.objects[key]

        with migrated.session_scope() as session:
            row = session.execute(
                text("SELECT object_key FROM reports WHERE id = :id"),
                {"id": summary.id},
            ).one()
            assert row.object_key == key

    def test_missing_object_falls_back_to_database_markdown(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import reports as reports_route

        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("REPORT_STORE_BACKEND", "postgres")
        store = _FakeStore()
        monkeypatch.setattr(reports_route, "_object_store", lambda: store)
        reports_route._reports.clear()
        reports_route._reports_seq = 0

        summary = reports_route.record_run_report(
            request_id="req-fallback", question="回退", answer="答案 Y",
        )
        expected = reports_route._reports[summary.id]["markdown"]
        store.objects.clear()

        reports_route._reports.clear()
        assert reports_route.get_report(summary.id).markdown == expected
        assert (
            reports_route.download_report(summary.id).body.decode("utf-8")
            == expected
        )

    def test_store_failure_does_not_break_report(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import reports as reports_route

        class _BrokenStore(_FakeStore):
            def put_report(self, report_id: str, markdown: str) -> str:
                raise RuntimeError("minio down")

        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("REPORT_STORE_BACKEND", "postgres")
        monkeypatch.setattr(reports_route, "_object_store", lambda: _BrokenStore())
        reports_route._reports.clear()
        reports_route._reports_seq = 0

        summary = reports_route.record_run_report(
            request_id="req-broken", question="存储故障", answer="答案 Z",
        )
        assert summary.id
        assert reports_route._reports[summary.id]["object_key"] is None
        assert reports_route.get_report(summary.id).markdown


@pytest.mark.integration
class TestMinioLive:
    """Opt-in live MinIO check; skipped unless a server is available."""

    @pytest.mark.skipif(
        os.environ.get("MINIO_INTEGRATION") != "1",
        reason="set MINIO_INTEGRATION=1 with a reachable MinIO server",
    )
    def test_put_and_get_roundtrip(self) -> None:
        from src.storage import get_report_object_store

        store = get_report_object_store()
        if store is None:
            pytest.fail("MINIO_INTEGRATION=1 but object storage is not configured")
        key = store.put_report("integration-report", "# live minio")
        try:
            assert store.get_report(key) == "# live minio"
        finally:
            store.remove_report(key)
            assert store.health()["ok"] is True
