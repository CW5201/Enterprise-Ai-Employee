"""Phase 3.3 Skill Center API route tests."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from src.core.config_loader import SkillSettings
from src.skills import (
    CallableCapabilityProvider,
    CapabilityRegistry,
    SkillEngine,
)
from src.skills.builtin import build_builtin_registry


def _user(
    *,
    permissions: tuple[str, ...] = ("tasks:read", "tasks:write"),
    superuser: bool = False,
) -> dict[str, Any]:
    return {
        "username": "tester",
        "roles": ("admin",) if superuser else ("employee",),
        "permissions": list(permissions),
        "is_superuser": superuser,
    }


def _engine(
    *,
    enabled: bool = True,
    capabilities: CapabilityRegistry | None = None,
    gate: Any = None,
) -> SkillEngine:
    return SkillEngine(
        build_builtin_registry(),
        capabilities or CapabilityRegistry(),
        SkillSettings(enabled=enabled, audit_limit=100),
        approval_gate=gate,
    )


def _patch_engine(monkeypatch: pytest.MonkeyPatch, engine: SkillEngine) -> None:
    from src.api.routes import skills as skills_route

    monkeypatch.setattr(skills_route, "get_engine", lambda: engine)


def _analysis_capabilities() -> CapabilityRegistry:
    capabilities = CapabilityRegistry()
    capabilities.register("sql.query", CallableCapabilityProvider(lambda **kw: {
        "columns": ["customer", "total_sales"],
        "rows": [["A", 100], ["B", 80]],
        "row_count": 2,
        "truncated": False,
    }))
    capabilities.register("analysis.compute", CallableCapabilityProvider(
        lambda **kw: {
            "operation": "top_n",
            "result": {"rows": [["A", 100], ["B", 80]]},
            "input_rows": 2,
        },
    ))
    capabilities.register("verification.check", CallableCapabilityProvider(
        lambda **kw: {
            "status": "supported",
            "checks": [],
            "supported_claims": 1,
            "unsupported_claims": 0,
            "conflicts": 0,
        },
    ))
    capabilities.register("chart.build", CallableCapabilityProvider(
        lambda **kw: {"chart_type": "bar", "series": []},
    ))
    capabilities.register("report.assemble", CallableCapabilityProvider(
        lambda **kw: {"report_markdown": "# 报告", "format": "markdown"},
    ))
    return capabilities


class TestListAndDetail:
    def test_list_returns_builtin_skills(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import skills as skills_route

        _patch_engine(monkeypatch, _engine())
        skills = skills_route.list_skills(include_unpublished=False, user=_user())
        names = {skill.name for skill in skills}
        assert names == {
            "weekly_report",
            "business_analysis",
            "meeting_management",
            "task_followup",
        }
        weekly = next(skill for skill in skills if skill.name == "weekly_report")
        assert weekly.input_schema["additionalProperties"] is False
        assert any(step.risk_level == "high" for step in weekly.steps)
        assert weekly.requires_approval is True

    def test_detail_and_unknown(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import skills as skills_route

        _patch_engine(monkeypatch, _engine())
        detail = skills_route.get_skill(
            "business_analysis",
            version=None,
            include_unpublished=False,
            user=_user(),
        )
        assert detail.qualified_name == "business_analysis@1.0.0"
        assert detail.effective_risk == "low"
        assert detail.requires_approval is False

        with pytest.raises(HTTPException) as excinfo:
            skills_route.get_skill(
                "does_not_exist",
                version=None,
                include_unpublished=False,
                user=_user(),
            )
        assert excinfo.value.status_code == 404

    def test_disabled_center_is_inert(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import skills as skills_route

        _patch_engine(monkeypatch, _engine(enabled=False))
        assert skills_route.list_skills(include_unpublished=False, user=_user()) == []
        with pytest.raises(HTTPException) as excinfo:
            skills_route.get_skill(
                "weekly_report",
                version=None,
                include_unpublished=False,
                user=_user(),
            )
        assert excinfo.value.status_code == 503


class TestRun:
    def test_read_skill_runs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import skills as skills_route

        _patch_engine(monkeypatch, _engine(capabilities=_analysis_capabilities()))
        result = skills_route.run_skill(
            "business_analysis",
            skills_route.SkillRunRequest(inputs={"top_n": 2}),
            user=_user(),
        )
        assert result.status == "succeeded"
        assert result.ok is True
        assert result.output["report"]["report_markdown"] == "# 报告"

    def test_high_risk_step_returns_approval_required(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import skills as skills_route

        capabilities = CapabilityRegistry()
        capabilities.register("calendar.list", CallableCapabilityProvider(
            lambda **kw: {"events": []},
        ))
        capabilities.register("calendar.create", CallableCapabilityProvider(
            lambda **kw: {"status": "created", "event": kw},
        ))
        capabilities.register("tasks.create", CallableCapabilityProvider(
            lambda **kw: {"task": kw},
        ))
        capabilities.register("email.send", CallableCapabilityProvider(
            lambda **kw: {"sent": True},
        ))
        capabilities.register("text.render", CallableCapabilityProvider(
            lambda **kw: {"text": kw["template"].format(**kw.get("values", {}))},
        ))
        _patch_engine(monkeypatch, _engine(capabilities=capabilities))
        result = skills_route.run_skill(
            "meeting_management",
            skills_route.SkillRunRequest(
                inputs={
                    "title": "复盘会",
                    "start": "2026-12-11T09:00:00+08:00",
                    "end": "2026-12-11T10:00:00+08:00",
                    "attendees": "a@example.com",
                },
            ),
            user=_user(),
        )
        assert result.status == "approval_required"
        assert result.approval_required is True
        assert result.ok is False
        blocked = result.steps[-1]
        assert blocked.step_id == "create_event"
        assert blocked.approval is not None
        assert blocked.approval["approved"] is False

    def test_validation_error_maps_to_422(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import skills as skills_route

        _patch_engine(monkeypatch, _engine(capabilities=_analysis_capabilities()))
        with pytest.raises(HTTPException) as excinfo:
            skills_route.run_skill(
                "task_followup",
                skills_route.SkillRunRequest(inputs={}),
                user=_user(),
            )
        assert excinfo.value.status_code == 422
        assert isinstance(excinfo.value.detail, dict)
        assert excinfo.value.detail["errors"]

    def test_permission_error_maps_to_403(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import skills as skills_route

        _patch_engine(monkeypatch, _engine(capabilities=_analysis_capabilities()))
        with pytest.raises(HTTPException) as excinfo:
            skills_route.run_skill(
                "meeting_management",
                skills_route.SkillRunRequest(
                    inputs={
                        "title": "x",
                        "start": "2026-12-11T09:00:00+08:00",
                        "end": "2026-12-11T10:00:00+08:00",
                        "attendees": "a@example.com",
                    },
                ),
                user=_user(permissions=("tasks:read",)),
            )
        assert excinfo.value.status_code == 403

    def test_disabled_run_maps_to_503(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import skills as skills_route

        _patch_engine(monkeypatch, _engine(enabled=False))
        with pytest.raises(HTTPException) as excinfo:
            skills_route.run_skill(
                "weekly_report",
                skills_route.SkillRunRequest(inputs={}),
                user=_user(),
            )
        assert excinfo.value.status_code == 503

    def test_audit_records_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import skills as skills_route

        engine = _engine(capabilities=_analysis_capabilities())
        _patch_engine(monkeypatch, engine)
        skills_route.run_skill(
            "business_analysis",
            skills_route.SkillRunRequest(inputs={"top_n": 2}),
            user=_user(),
        )
        records = skills_route.list_skill_audit(limit=50, user=_user(
            permissions=("audit:read",),
        ))
        assert records
        assert any(record.step_id is None and record.status == "succeeded" for record in records)


class TestAppWiring:
    def test_disabled_routes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import skills as skills_route

        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EAE_AUTH_MODE", "off")
        monkeypatch.setenv("SKILLS_ENABLED", "false")
        import src.api.main as main_module

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        skills_route.reset_engine()
        try:
            with TestClient(main_module.create_app()) as client:
                listed = client.get("/api/skills")
                assert listed.status_code == 200
                assert listed.json() == []

                detail = client.get("/api/skills/weekly_report")
                assert detail.status_code == 503

                ran = client.post(
                    "/api/skills/weekly_report/run", json={"inputs": {}},
                )
                assert ran.status_code == 503
        finally:
            skills_route.reset_engine()

    def test_enabled_open_mode_lists_builtin_skills(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import skills as skills_route

        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EAE_AUTH_MODE", "off")
        monkeypatch.setenv("SKILLS_ENABLED", "true")
        import src.api.main as main_module

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        skills_route.reset_engine()
        try:
            with TestClient(main_module.create_app()) as client:
                listed = client.get("/api/skills")
                assert listed.status_code == 200
                assert {item["name"] for item in listed.json()} == {
                    "weekly_report",
                    "business_analysis",
                    "meeting_management",
                    "task_followup",
                }
        finally:
            skills_route.reset_engine()
