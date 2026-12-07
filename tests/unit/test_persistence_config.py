"""Phase 1.2 unit tests: persistence backend selection and timestamp helpers.

No network connection is opened here.  Real repository behaviour is covered by
``tests/integration/test_task_report_persistence.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from src.core.config_loader import PersistenceSettings, get_settings
from src.db.repositories import get_report_repository, get_task_repository
from src.db.repositories.report_repository import PostgresReportRepository
from src.db.repositories.task_repository import (
    PostgresTaskRepository,
    format_timestamp,
    parse_timestamp,
)


@pytest.fixture(autouse=True)
def _reset_factory_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the once-per-process warning cache from leaking between tests."""
    import src.db.repositories as repositories

    monkeypatch.setattr(repositories, "_warned", set())


@pytest.mark.unit
class TestPersistenceSettings:
    def test_defaults_are_memory(self) -> None:
        settings = PersistenceSettings()
        assert settings.task_store == "memory"
        assert settings.report_store == "memory"

    def test_environment_overrides_both_switches(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TASK_STORE_BACKEND", "postgres")
        monkeypatch.setenv("REPORT_STORE_BACKEND", "Postgres")
        settings = get_settings().persistence
        assert settings.task_store == "postgres"
        assert settings.report_store == "postgres"

    def test_values_are_normalised(self) -> None:
        settings = PersistenceSettings.from_dict(
            {"task_store": "  MEMORY ", "report_store": "Postgres"}
        )
        assert settings.task_store == "memory"
        assert settings.report_store == "postgres"


@pytest.mark.unit
class TestRepositoryFactory:
    def test_memory_backend_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("TASK_STORE_BACKEND", "memory")
        monkeypatch.setenv("REPORT_STORE_BACKEND", "memory")
        assert get_task_repository() is None
        assert get_report_repository() is None

    def test_invalid_backend_falls_back_to_memory(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TASK_STORE_BACKEND", "redis")
        monkeypatch.setenv("POSTGRES_ENABLED", "true")
        assert get_task_repository() is None

    def test_postgres_without_database_config_falls_back(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TASK_STORE_BACKEND", "postgres")
        monkeypatch.delenv("POSTGRES_ENABLED", raising=False)
        monkeypatch.delenv("DATABASE_URL", raising=False)
        assert get_task_repository() is None

    def test_postgres_with_config_returns_repository(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("TASK_STORE_BACKEND", "postgres")
        monkeypatch.setenv("REPORT_STORE_BACKEND", "postgres")
        monkeypatch.setenv("POSTGRES_ENABLED", "true")
        monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
        monkeypatch.setenv("POSTGRES_PORT", "1")
        monkeypatch.delenv("DATABASE_URL", raising=False)
        task_repo = get_task_repository()
        report_repo = get_report_repository()
        assert isinstance(task_repo, PostgresTaskRepository)
        assert isinstance(report_repo, PostgresReportRepository)


@pytest.mark.unit
class TestTimestampHelpers:
    def test_roundtrip_is_second_resolution_utc(self) -> None:
        rendered = "2026-12-07T08:09:10Z"
        parsed = parse_timestamp(rendered)
        assert parsed.tzinfo is not None
        assert parsed.utcoffset() == UTC.utcoffset(None)
        assert format_timestamp(parsed) == rendered

    def test_naive_datetime_is_treated_as_utc(self) -> None:
        naive = datetime(2026, 12, 7, 8, 9, 10)
        assert format_timestamp(naive) == "2026-12-07T08:09:10Z"
