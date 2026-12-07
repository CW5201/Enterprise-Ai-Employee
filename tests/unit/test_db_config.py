"""Phase 1.1 unit tests: PostgreSQL configuration and lazy engine creation.

These tests never open a network connection.  Real connection, transaction and
Alembic behaviour lives in ``tests/integration/test_postgres_infra.py``.
"""

from __future__ import annotations

import pytest
from sqlalchemy.engine import URL

from src.core.config_loader import DatabaseSettings, get_settings
from src.core.exceptions import ConfigError
from src.db.config import build_database_url, connect_args, safe_database_url
from src.db.database import Database, _safe_error, database_health


@pytest.mark.unit
class TestDatabaseUrl:
    def test_discrete_fields_build_psycopg_url(self) -> None:
        settings = DatabaseSettings(
            host="db.internal", port=55432, user="eae",
            password="secret", name="eae_test",
        )
        url = build_database_url(settings)
        assert isinstance(url, URL)
        assert url.drivername == "postgresql+psycopg"
        assert url.host == "db.internal"
        assert url.port == 55432
        assert url.username == "eae"
        assert url.password == "secret"
        assert url.database == "eae_test"

    def test_database_url_override_wins(self) -> None:
        settings = DatabaseSettings(
            url="postgresql://override:opw@override-host:6000/override_db",
            host="ignored-host", name="ignored_db",
        )
        url = build_database_url(settings)
        assert url.host == "override-host"
        assert url.port == 6000
        assert url.database == "override_db"
        assert url.password == "opw"

    def test_bare_postgres_scheme_is_normalised(self) -> None:
        url = build_database_url(
            DatabaseSettings(url="postgres://u:p@localhost:5432/db_test")
        )
        assert url.drivername == "postgresql+psycopg"

    def test_password_is_encoded_and_masked(self) -> None:
        settings = DatabaseSettings(
            host="localhost", user="eae",
            password="p@ss/word:with%chars", name="eae_test",
        )
        url = build_database_url(settings)
        # SQLAlchemy stores the raw password and encodes it on render.
        assert url.password == "p@ss/word:with%chars"
        safe = safe_database_url(settings)
        assert "p@ss/word:with%chars" not in safe
        assert "***" in safe

    @pytest.mark.parametrize(
        "dsn",
        ["sqlite:///local.db", "mysql://u:p@localhost/db", "duckdb:///x.duckdb"],
    )
    def test_non_postgres_dsn_is_rejected(self, dsn: str) -> None:
        with pytest.raises(ConfigError):
            build_database_url(DatabaseSettings(url=dsn))

    def test_connect_args_uses_configured_timeout(self) -> None:
        settings = DatabaseSettings(connect_timeout_seconds=9)
        assert connect_args(settings) == {"connect_timeout": 9}


@pytest.mark.unit
class TestDatabaseSettings:
    def test_configured_requires_enable_or_url(self) -> None:
        assert DatabaseSettings().configured is False
        assert DatabaseSettings(enabled=True).configured is True
        assert DatabaseSettings(url="postgresql://u:p@h/db").configured is True

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("true", True), ("1", True), ("yes", True),
         ("false", False), ("0", False), ("", False)],
    )
    def test_boolean_parsing(self, raw: str, expected: bool) -> None:
        assert DatabaseSettings.from_dict({"enabled": raw}).enabled is expected
        assert DatabaseSettings.from_dict({"pool_pre_ping": raw}).pool_pre_ping is expected

    def test_settings_section_reads_environment(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.setenv("POSTGRES_ENABLED", "true")
        monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
        monkeypatch.setenv("POSTGRES_PORT", "55432")
        monkeypatch.setenv("POSTGRES_DB", "eae_test")
        monkeypatch.setenv("POSTGRES_USER", "eae")
        monkeypatch.setenv("POSTGRES_PASSWORD", "unit-secret")
        monkeypatch.setenv("POSTGRES_POOL_SIZE", "7")

        settings = get_settings().database
        assert settings.enabled is True
        assert settings.host == "127.0.0.1"
        assert settings.port == 55432
        assert settings.name == "eae_test"
        assert settings.user == "eae"
        assert settings.password == "unit-secret"
        assert settings.pool_size == 7


@pytest.mark.unit
class TestDatabaseLifecycleHelpers:
    def test_engine_creation_does_not_connect(self) -> None:
        # Port 1 is closed; create_engine is lazy, so this must not raise.
        db = Database(DatabaseSettings(
            host="127.0.0.1", port=1, password="x", name="no_such_db",
            connect_timeout_seconds=1,
        ))
        try:
            assert db.engine is not None
            assert db.engine.dialect.name == "postgresql"
        finally:
            db.dispose()

    def test_disabled_health_is_not_configured_without_connecting(self) -> None:
        db = Database(DatabaseSettings(host="127.0.0.1", port=1))
        try:
            health = db.health_check()
        finally:
            db.dispose()
        assert health["ok"] is False
        assert health["configured"] is False
        assert health["status"] == "not_configured"
        assert health["latency_ms"] == 0.0

    def test_module_health_is_not_configured_when_disabled(self) -> None:
        health = database_health(DatabaseSettings(host="127.0.0.1", port=1))
        assert health["status"] == "not_configured"
        assert health["configured"] is False

    def test_safe_error_masks_password(self) -> None:
        settings = DatabaseSettings(password="top-secret")
        message = _safe_error(
            RuntimeError("connection failed for top-secret"), settings,
        )
        assert "top-secret" not in message
        assert "***" in message
