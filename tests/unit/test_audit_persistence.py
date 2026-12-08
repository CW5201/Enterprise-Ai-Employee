"""Phase 1.4 unit tests: audit persistence selection and memory ledger.

No database connection is opened here.  Real PostgreSQL behaviour is covered
by ``tests/integration/test_task_report_persistence.py`` (audit section).
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from src.core.config_loader import PersistenceSettings, get_settings
from src.db.repositories import get_audit_repository
from src.db.repositories.audit_repository import PostgresAuditRepository


@pytest.fixture(autouse=True)
def _reset_factory_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the once-per-process warning cache from leaking between tests."""
    import src.db.repositories as repositories

    monkeypatch.setattr(repositories, "_warned", set())


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
    monkeypatch.setenv("AUDIT_STORE_BACKEND", "memory")

    from src.api.main import create_app
    from src.api.routes import audit as audit_route

    audit_route._audit_logs.clear()
    audit_route._audit_seq = 0
    with TestClient(create_app()) as test_client:
        yield test_client
    audit_route._audit_logs.clear()
    audit_route._audit_seq = 0


def _call(
    tool: str,
    *,
    ok: bool = True,
    error: str | None = None,
    input: dict | None = None,
    evidence_ref: str | None = None,
    audit_id: str | None = None,
) -> dict:
    return {
        "tool": tool,
        "ok": ok,
        "input": input or {},
        "error": error,
        "evidence_ref": evidence_ref,
        "duration_ms": 1.5,
        "audit_id": audit_id or f"req-step-{tool}",
    }


@pytest.mark.unit
class TestAuditSettings:
    def test_defaults_are_memory(self) -> None:
        settings = PersistenceSettings()
        assert settings.audit_store == "memory"

    def test_environment_overrides_audit_switch(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("AUDIT_STORE_BACKEND", "Postgres")
        assert get_settings().persistence.audit_store == "postgres"

    def test_values_are_normalised(self) -> None:
        settings = PersistenceSettings.from_dict({"audit_store": "  MEMORY "})
        assert settings.audit_store == "memory"


@pytest.mark.unit
class TestAuditRepositoryFactory:
    def test_memory_backend_returns_none(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("AUDIT_STORE_BACKEND", "memory")
        assert get_audit_repository() is None

    def test_invalid_backend_falls_back_to_memory(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("AUDIT_STORE_BACKEND", "redis")
        monkeypatch.setenv("POSTGRES_ENABLED", "true")
        assert get_audit_repository() is None

    def test_postgres_without_database_config_falls_back(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("AUDIT_STORE_BACKEND", "postgres")
        monkeypatch.delenv("POSTGRES_ENABLED", raising=False)
        monkeypatch.delenv("DATABASE_URL", raising=False)
        assert get_audit_repository() is None

    def test_postgres_with_config_returns_repository(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("AUDIT_STORE_BACKEND", "postgres")
        monkeypatch.setenv("POSTGRES_ENABLED", "true")
        monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
        monkeypatch.setenv("POSTGRES_PORT", "1")
        monkeypatch.delenv("DATABASE_URL", raising=False)
        assert isinstance(get_audit_repository(), PostgresAuditRepository)


@pytest.mark.unit
class TestAuditMemoryLedger:
    def _seed(self) -> None:
        from src.api.routes.audit import record_tool_calls

        record_tool_calls(
            request_id="req-1",
            question="Q1",
            tool_calls=[
                _call("sql", ok=True, input={"sql": "SELECT 1"}, audit_id="req-1-step1"),
                _call("rag", ok=False, error="retrieval failed", audit_id="req-1-step2"),
            ],
        )
        record_tool_calls(
            request_id="req-2",
            question="Q2",
            tool_calls=[_call("kg", ok=True, input={"template_id": "orders"})],
        )

    def test_recording_and_listing(self, client: TestClient) -> None:
        self._seed()
        response = client.get("/api/audit")
        assert response.status_code == 200
        body = response.json()
        assert [r["tool"] for r in body] == ["kg", "rag", "sql"]
        assert response.headers["X-Total-Count"] == "3"
        # List projection never exposes the input payload.
        assert "input" not in body[0]

    def test_filters(self, client: TestClient) -> None:
        self._seed()
        by_request = client.get("/api/audit", params={"request_id": "req-1"})
        assert [r["tool"] for r in by_request.json()] == ["rag", "sql"]
        assert by_request.headers["X-Total-Count"] == "2"

        failed = client.get("/api/audit", params={"ok": "false"})
        assert [r["tool"] for r in failed.json()] == ["rag"]

        by_tool = client.get("/api/audit", params={"tool": "sql"})
        assert [r["tool"] for r in by_tool.json()] == ["sql"]

    def test_pagination(self, client: TestClient) -> None:
        self._seed()
        page = client.get("/api/audit", params={"limit": 1, "offset": 1})
        assert [r["tool"] for r in page.json()] == ["rag"]
        assert page.headers["X-Total-Count"] == "3"

        past_end = client.get("/api/audit", params={"offset": 99})
        assert past_end.json() == []
        assert past_end.headers["X-Total-Count"] == "3"

    def test_detail_includes_input_and_unknown_is_404(
        self, client: TestClient,
    ) -> None:
        self._seed()
        listing = client.get("/api/audit").json()
        sql_id = next(r["id"] for r in listing if r["tool"] == "sql")
        detail = client.get(f"/api/audit/{sql_id}")
        assert detail.status_code == 200
        assert detail.json()["input"] == {"sql": "SELECT 1"}

        missing = client.get("/api/audit/does-not-exist")
        assert missing.status_code == 404

    def test_empty_ledger(self, client: TestClient) -> None:
        response = client.get("/api/audit")
        assert response.json() == []
        assert response.headers["X-Total-Count"] == "0"

    def test_empty_tool_calls_are_a_noop(self, client: TestClient) -> None:
        from src.api.routes.audit import record_tool_calls

        assert record_tool_calls(request_id="r", question="q", tool_calls=[]) == 0
        assert client.get("/api/audit").json() == []
