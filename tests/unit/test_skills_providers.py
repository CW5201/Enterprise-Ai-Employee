"""Phase 3.2 provider / built-in skill unit tests."""

from __future__ import annotations

from typing import Any

from src.core.config_loader import SkillSettings
from src.skills import (
    AllowAllApprovalGate,
    CallableCapabilityProvider,
    CapabilityRegistry,
    SkillEngine,
)
from src.skills.builtin import build_builtin_registry, builtin_skills
from src.skills.providers import (
    CalendarProvider,
    EmailProvider,
    MetricsVerificationProvider,
    ReportProvider,
    SqlQueryProvider,
    TaskOverdueProvider,
    TextRenderProvider,
)


class TestBuiltinDefinitions:
    def test_four_skills_register(self) -> None:
        registry = build_builtin_registry()
        skills = {skill.name: skill for skill in registry.list()}
        assert set(skills) == {
            "weekly_report",
            "business_analysis",
            "meeting_management",
            "task_followup",
        }
        assert all(skill.status == "published" for skill in skills.values())
        assert all(skill.version == "1.0.0" for skill in skills.values())

    def test_high_risk_write_steps_declared(self) -> None:
        skills = {skill.name: skill for skill in builtin_skills()}
        high_steps = {
            step.capability
            for step in skills["meeting_management"].steps
            if step.risk_level == "high"
        }
        assert high_steps == {"calendar.create", "tasks.create", "email.send"}
        reminder = [
            step
            for step in skills["task_followup"].steps
            if step.id == "reminder"
        ][0]
        assert reminder.risk_level == "high"
        assert skills["task_followup"].requires_approval is True

    def test_weekly_email_is_conditional(self) -> None:
        weekly = next(s for s in builtin_skills() if s.name == "weekly_report")
        notify = next(step for step in weekly.steps if step.id == "notify")
        assert notify.when == {"$input": "send_email", "default": False}
        assert notify.required is False
        assert notify.risk_level == "high"


class TestTextRenderProvider:
    def test_renders_values(self) -> None:
        result = TextRenderProvider().call(
            {"template": "Hi {name}", "values": {"name": "Ada"}},
        )
        assert result.ok is True
        assert result.data == {"text": "Hi Ada"}

    def test_missing_placeholder_is_structured(self) -> None:
        result = TextRenderProvider().call(
            {"template": "Hi {name}", "values": {}},
        )
        assert result.ok is False
        assert "template rendering failed" in (result.error or "")


class TestOverdueProvider:
    def test_detects_overdue_and_stuck_tasks(self) -> None:
        result = TaskOverdueProvider().call(
            {
                "tasks": [
                    {
                        "id": "old",
                        "status": "running",
                        "created_at": "2026-01-01T00:00:00+00:00",
                        "question": "old task",
                    },
                    {
                        "id": "done",
                        "status": "completed",
                        "created_at": "2026-01-01T00:00:00+00:00",
                    },
                    {"id": "flagged", "status": "overdue"},
                ],
                "as_of": "2026-12-10T00:00:00+00:00",
                "max_age_hours": 24,
            }
        )
        assert result.ok is True
        ids = {item["task_id"] for item in result.data["tasks"]}
        assert ids == {"old", "flagged"}
        assert result.data["count"] == 2


class TestVerificationProvider:
    def test_supported_when_source_and_metric_exist(self) -> None:
        result = MetricsVerificationProvider().call(
            {
                "source": {"row_count": 3, "rows": [[1], [2], [3]]},
                "analysis": {"result": {"growth_rate": 0.12}},
            }
        )
        assert result.ok is True
        assert result.data["status"] == "supported"
        assert result.data["supported_claims"] == 1

    def test_unsupported_when_source_empty(self) -> None:
        result = MetricsVerificationProvider().call(
            {
                "source": {"row_count": 0, "rows": []},
                "analysis": {"result": {"growth_rate": None}},
                "min_rows": 1,
            }
        )
        assert result.ok is False
        assert result.data["status"] == "unsupported"


class TestUnconfiguredProviders:
    def test_calendar_never_fabricates_events(self) -> None:
        result = CalendarProvider().list_events()
        assert result.ok is False
        assert result.metadata["available"] is False

    def test_email_never_claims_sent(self) -> None:
        result = EmailProvider().send_email(
            to="a@example.com", subject="x", body="y",
        )
        assert result.ok is False
        assert result.metadata["sent"] is False

    def test_sql_guard_rejects_writes(self) -> None:
        result = SqlQueryProvider().call({"sql": "DELETE FROM Sales_Invoices"})
        assert result.ok is False
        assert "guard" in (result.error or "").lower()


class TestReportProvider:
    def test_sections_become_markdown(self) -> None:
        result = ReportProvider().call(
            {
                "question": "demo",
                "sections": [{"title": "Metrics", "data": {"value": 1}}],
                "evidence": [{"source_type": "duckdb", "source_ref": "x"}],
            }
        )
        assert result.ok is True
        markdown = result.data["report_markdown"]
        assert "# 企业AI员工报告" in markdown
        assert "Metrics" in markdown
        assert "value" in markdown


class TestConditionalSteps:
    def _engine(self, capabilities: CapabilityRegistry) -> SkillEngine:
        return SkillEngine(
            build_builtin_registry(),
            capabilities,
            SkillSettings(enabled=True, audit_limit=20),
            approval_gate=AllowAllApprovalGate(),
        )

    def test_false_when_skips_email(self) -> None:
        calls: list[dict[str, Any]] = []

        def fake_email(**kwargs: Any) -> Any:
            calls.append(kwargs)
            return {"sent": True}

        capabilities = CapabilityRegistry()
        capabilities.register("sql.query", CallableCapabilityProvider(lambda **kwargs: {
            "columns": ["total_sales"],
            "rows": [[100], [110]],
            "row_count": 2,
        }))
        capabilities.register("analysis.compute", CallableCapabilityProvider(lambda **kwargs: {
            "operation": "growth_rate",
            "result": {"growth_rate": 0.1},
            "input_rows": 2,
        }))
        capabilities.register("chart.build", CallableCapabilityProvider(
            lambda **kwargs: {"series": []},
        ))
        capabilities.register("report.assemble", CallableCapabilityProvider(
            lambda **kwargs: {
                "report_markdown": "# report",
                "format": "markdown",
            },
        ))
        capabilities.register("text.render", CallableCapabilityProvider(
            lambda **kwargs: {"text": kwargs["template"]},
        ))
        capabilities.register("email.send", CallableCapabilityProvider(fake_email))

        result = self._engine(capabilities).run("weekly_report", {})
        assert result.ok is True
        assert calls == []
        notify = next(step for step in result.steps if step.step_id == "notify")
        assert notify.status == "skipped"
        assert notify.ok is True
