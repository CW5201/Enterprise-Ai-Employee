"""Phase 3.4 Skill Center acceptance through the real HTTP API.

No tool is mocked.  The read steps use the real DuckDB WWI database and the
real internal tools; the API is exercised through FastAPI's TestClient.  The
high-risk email step is blocked by the default approval gate, and a recording
email provider proves it was never called.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from src.core.config_loader import SkillSettings
from src.core.sql_executor import default_database_path
from src.skills import CallableCapabilityProvider, CapabilityRegistry, SkillEngine
from src.skills.builtin import build_builtin_registry
from src.skills.providers.internal import (
    AnalysisProvider,
    ChartProvider,
    MetricsVerificationProvider,
    ReportProvider,
    SqlQueryProvider,
    TextRenderProvider,
)

pytestmark = pytest.mark.integration


class _EmailRecorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"sent": True}


def _capabilities(email: _EmailRecorder) -> CapabilityRegistry:
    capabilities = CapabilityRegistry()
    capabilities.register("sql.query", SqlQueryProvider())
    capabilities.register("analysis.compute", AnalysisProvider())
    capabilities.register("chart.build", ChartProvider())
    capabilities.register("report.assemble", ReportProvider())
    capabilities.register("verification.check", MetricsVerificationProvider())
    capabilities.register("text.render", TextRenderProvider())
    capabilities.register("email.send", CallableCapabilityProvider(email))
    return capabilities


def _engine(email: _EmailRecorder) -> SkillEngine:
    return SkillEngine(
        build_builtin_registry(),
        _capabilities(email),
        SkillSettings(enabled=True, audit_limit=200),
    )


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    if not default_database_path().exists():
        pytest.skip("data/runtime/wwi.duckdb is missing; run scripts/import_wwi.py")

    monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
    monkeypatch.setenv("EAE_AUTH_MODE", "off")
    monkeypatch.setenv("SKILLS_ENABLED", "true")

    email = _EmailRecorder()
    engine = _engine(email)

    import src.api.main as main_module
    from src.api.routes import skills as skills_route

    monkeypatch.setattr(skills_route, "get_engine", lambda: engine)
    monkeypatch.setattr(main_module, "_create_employee", lambda: object())
    with TestClient(main_module.create_app()) as test_client:
        yield test_client, email


class TestAcceptance:
    def test_catalog_is_declarative(self, client: Any) -> None:
        test_client, _email = client
        response = test_client.get("/api/skills")
        assert response.status_code == 200
        catalog = {item["name"]: item for item in response.json()}
        assert set(catalog) == {
            "weekly_report",
            "business_analysis",
            "meeting_management",
            "task_followup",
        }
        for item in catalog.values():
            assert item["input_schema"]["type"] == "object"
            assert item["steps"]
            for step in item["steps"]:
                # Declarative: a step names a capability and carries no code.
                assert isinstance(step["capability"], str)
                assert "code" not in step
                assert "script" not in step

    def test_read_skill_runs_on_real_duckdb(self, client: Any) -> None:
        test_client, _email = client
        response = test_client.post(
            "/api/skills/business_analysis/run", json={"inputs": {"top_n": 3}},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "succeeded"
        assert body["ok"] is True
        assert body["output"]["top_customers"]["row_count"] > 0
        assert body["output"]["verify"]["status"] == "supported"

    def test_high_risk_run_is_blocked_without_side_effect(self, client: Any) -> None:
        test_client, email = client
        response = test_client.post(
            "/api/skills/weekly_report/run",
            json={"inputs": {"send_email": True, "recipient": "boss@example.com"}},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "approval_required"
        assert body["approval_required"] is True
        assert body["ok"] is False
        blocked = next(step for step in body["steps"] if step["step_id"] == "notify")
        assert blocked["status"] == "approval_required"
        assert blocked["approval"]["approved"] is False
        assert blocked["approval"]["reason"]
        # The write capability was never invoked.
        assert email.calls == []

    def test_audit_exposes_blocked_step(self, client: Any) -> None:
        test_client, _email = client
        test_client.post(
            "/api/skills/weekly_report/run",
            json={"inputs": {"send_email": True, "recipient": "boss@example.com"}},
        )
        response = test_client.get("/api/skills/audit?limit=50")
        assert response.status_code == 200
        records = response.json()
        assert records
        blocked = [
            record for record in records
            if record["step_id"] == "notify" and record["approval_required"]
        ]
        assert blocked
        summary = [
            record for record in records
            if record["step_id"] is None and record["status"] == "approval_required"
        ]
        assert summary

    def test_invalid_input_returns_structured_422(self, client: Any) -> None:
        test_client, _email = client
        response = test_client.post(
            "/api/skills/task_followup/run", json={"inputs": {}},
        )
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail["errors"]
        assert detail["errors"][0]["validator"] == "required"

    def test_unknown_skill_returns_404(self, client: Any) -> None:
        test_client, _email = client
        response = test_client.post(
            "/api/skills/not_a_skill/run", json={"inputs": {}},
        )
        assert response.status_code == 404
