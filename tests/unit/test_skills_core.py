"""Phase 3.1 Skill Center core unit tests."""

from __future__ import annotations

from typing import Any

import pytest

from src.core.config_loader import SkillSettings
from src.skills import (
    AllowAllApprovalGate,
    ApprovalDecision,
    CallableCapabilityProvider,
    CapabilityRegistry,
    CapabilityResult,
    SkillDefinition,
    SkillDependencyError,
    SkillDisabledError,
    SkillEngine,
    SkillNotFoundError,
    SkillPermissionError,
    SkillRegistry,
    SkillStep,
    SkillValidationError,
    StaticApprovalGate,
    validate_inputs,
)


def _skill(
    *,
    name: str = "demo",
    version: str = "1.0.0",
    status: str = "published",
    permissions: tuple[str, ...] = (),
    steps: list[SkillStep] | None = None,
    input_schema: dict[str, Any] | None = None,
) -> SkillDefinition:
    return SkillDefinition(
        name=name,
        version=version,
        description="demo skill",
        status=status,
        permissions=permissions,
        input_schema=(
            input_schema
            if input_schema is not None
            else {
                "type": "object",
                "properties": {"text": {"type": "string"}},
                "required": ["text"],
                "additionalProperties": False,
            }
        ),
        steps=(
            steps
            if steps is not None
            else [
                SkillStep(
                    id="echo",
                    capability="echo",
                    input={"text": {"$input": "text"}},
                )
            ]
        ),
    )


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"echo": kwargs}


def _engine(
    skill: SkillDefinition,
    *,
    capabilities: CapabilityRegistry | None = None,
    settings: SkillSettings | None = None,
    **kwargs: Any,
) -> SkillEngine:
    registry = SkillRegistry()
    registry.register(skill)
    return SkillEngine(
        registry,
        capabilities or CapabilityRegistry(),
        settings or SkillSettings(enabled=True, audit_limit=50),
        **kwargs,
    )


class TestSettingsAndModels:
    def test_settings_default_disabled(self) -> None:
        settings = SkillSettings.from_dict({})
        assert settings.enabled is False
        assert settings.configured is False
        assert settings.max_steps == 20

    def test_settings_parse_env_style_values(self) -> None:
        settings = SkillSettings.from_dict(
            {
                "enabled": "true",
                "max_steps": "5",
                "audit_limit": "20",
                "allow_unpublished": "yes",
            }
        )
        assert settings.enabled is True
        assert settings.max_steps == 5
        assert settings.audit_limit == 20
        assert settings.allow_unpublished is True

    def test_effective_risk_and_approval(self) -> None:
        skill = _skill(
            steps=[
                SkillStep(id="read", capability="echo", risk_level="low"),
                SkillStep(id="send", capability="echo", risk_level="high"),
            ],
        )
        assert skill.effective_risk == "high"
        assert skill.requires_approval is True
        assert skill.required_capabilities == ("echo",)

    def test_duplicate_step_ids_rejected(self) -> None:
        with pytest.raises(SkillValidationError):
            _skill(
                steps=[
                    SkillStep(id="same", capability="echo"),
                    SkillStep(id="same", capability="echo"),
                ],
            )

    def test_invalid_risk_rejected(self) -> None:
        with pytest.raises(SkillValidationError):
            SkillStep(id="x", capability="echo", risk_level="critical")

    def test_skill_requires_steps(self) -> None:
        with pytest.raises(SkillValidationError):
            _skill(steps=[])


class TestValidation:
    def test_required_and_type_errors_are_structured(self) -> None:
        schema = {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        }
        with pytest.raises(SkillValidationError) as excinfo:
            validate_inputs(schema, {})
        assert excinfo.value.details["errors"][0]["validator"] == "required"
        assert excinfo.value.details["errors"][0]["path"] == ""

        with pytest.raises(SkillValidationError) as excinfo:
            validate_inputs(schema, {"text": 42})
        assert excinfo.value.details["errors"][0]["validator"] == "type"
        assert excinfo.value.details["errors"][0]["path"] == "text"

    def test_enum_and_additional_properties(self) -> None:
        schema = {
            "type": "object",
            "properties": {"mode": {"type": "string", "enum": ["a", "b"]}},
            "additionalProperties": False,
        }
        with pytest.raises(SkillValidationError) as excinfo:
            validate_inputs(schema, {"mode": "c"})
        assert excinfo.value.details["errors"][0]["validator"] == "enum"
        with pytest.raises(SkillValidationError):
            validate_inputs(schema, {"mode": "a", "extra": 1})

    def test_empty_schema_accepts_object(self) -> None:
        assert validate_inputs({}, {"anything": 1}) == {"anything": 1}


class TestRegistry:
    def test_register_and_get_latest_version(self) -> None:
        registry = SkillRegistry()
        registry.register(_skill(version="1.9.0"))
        registry.register(_skill(version="1.10.0"))
        latest = registry.get("demo")
        assert latest.version == "1.10.0"
        assert registry.get("demo", "1.9.0").version == "1.9.0"

    def test_duplicate_requires_replace(self) -> None:
        registry = SkillRegistry()
        registry.register(_skill())
        with pytest.raises(SkillValidationError):
            registry.register(_skill())
        replacement = _skill()
        replacement.description = "replaced"
        registry.register(replacement, replace=True)
        assert registry.get("demo").description == "replaced"

    def test_draft_hidden_unless_requested(self) -> None:
        registry = SkillRegistry()
        registry.register(_skill(status="draft"))
        assert registry.list() == []
        with pytest.raises(SkillNotFoundError):
            registry.get("demo")
        assert registry.get("demo", include_unpublished=True).status == "draft"
        assert [skill.version for skill in registry.list(include_unpublished=True)] == [
            "1.0.0"
        ]

    def test_disabled_never_runs(self) -> None:
        registry = SkillRegistry()
        registry.register(_skill())
        registry.disable("demo")
        with pytest.raises(SkillDisabledError):
            registry.get("demo", include_unpublished=True)

    def test_publish_and_deprecate(self) -> None:
        registry = SkillRegistry(clock=lambda: 123.0)
        registry.register(_skill(status="draft"))
        published = registry.publish("demo")
        assert published.status == "published"
        assert published.published_at == 123.0
        registry.deprecate("demo")
        assert registry.list() == []
        assert registry.list(include_unpublished=True)[0].status == "deprecated"

    def test_invalid_schema_rejected_on_register(self) -> None:
        registry = SkillRegistry()
        with pytest.raises(SkillValidationError):
            registry.register(
                _skill(
                    input_schema={
                        "type": "object",
                        "properties": {"x": {"type": "object", "required": "nope"}},
                    }
                )
            )

    def test_unknown_skill_and_version(self) -> None:
        registry = SkillRegistry()
        with pytest.raises(SkillNotFoundError):
            registry.get("missing")
        registry.register(_skill())
        with pytest.raises(SkillNotFoundError):
            registry.get("demo", "9.9.9")


class TestEngine:
    def test_success_resolves_input_and_step_references(self) -> None:
        recorder = _Recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(recorder))
        skill = _skill(
            steps=[
                SkillStep(
                    id="first",
                    capability="echo",
                    input={"text": {"$input": "text"}},
                ),
                SkillStep(
                    id="second",
                    capability="echo",
                    input={"text": {"$step": "first", "path": "echo.text"}},
                ),
            ],
        )
        result = _engine(skill, capabilities=capabilities).run(
            "demo", {"text": "hello"},
        )
        assert result.ok is True
        assert result.status == "succeeded"
        assert result.output["first"] == {"echo": {"text": "hello"}}
        assert result.output["second"] == {"echo": {"text": "hello"}}
        assert recorder.calls == [{"text": "hello"}, {"text": "hello"}]

    def test_invalid_input_is_rejected_before_execution(self) -> None:
        recorder = _Recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(recorder))
        engine = _engine(_skill(), capabilities=capabilities)
        with pytest.raises(SkillValidationError):
            engine.run("demo", {})
        assert recorder.calls == []

    def test_missing_required_capability_fails_before_any_step(self) -> None:
        recorder = _Recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(recorder))
        skill = _skill(
            steps=[
                SkillStep(id="ok", capability="echo", input={}),
                SkillStep(id="missing", capability="email.send", input={}),
            ],
        )
        engine = _engine(skill, capabilities=capabilities)
        with pytest.raises(SkillDependencyError) as excinfo:
            engine.run("demo", {"text": "hi"})
        assert excinfo.value.details["missing"] == ["email.send"]
        assert recorder.calls == []

    def test_missing_optional_capability_is_skipped(self) -> None:
        recorder = _Recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(recorder))
        skill = _skill(
            steps=[
                SkillStep(id="ok", capability="echo", input={}),
                SkillStep(
                    id="optional",
                    capability="chart",
                    input={},
                    required=False,
                    on_missing="skip",
                ),
            ],
        )
        result = _engine(skill, capabilities=capabilities).run(
            "demo", {"text": "hi"},
        )
        assert result.ok is True
        assert result.status == "succeeded"
        assert result.steps[1].status == "skipped"
        assert result.steps[1].error is not None

    def test_high_risk_step_is_blocked_by_default(self) -> None:
        recorder = _Recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(recorder))
        skill = _skill(
            steps=[
                SkillStep(
                    id="send",
                    capability="echo",
                    risk_level="high",
                    input={"text": {"$input": "text"}},
                )
            ],
        )
        result = _engine(skill, capabilities=capabilities).run(
            "demo", {"text": "hi"},
        )
        assert result.status == "approval_required"
        assert result.ok is False
        assert result.approval_required is True
        assert result.steps[0].approval is not None
        assert result.steps[0].approval["approved"] is False
        assert recorder.calls == []

    def test_approved_high_risk_step_executes(self) -> None:
        recorder = _Recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(recorder))
        skill = _skill(
            steps=[
                SkillStep(
                    id="send",
                    capability="echo",
                    risk_level="high",
                    input={"text": {"$input": "text"}},
                )
            ],
        )
        engine = _engine(
            skill,
            capabilities=capabilities,
            approval_gate=AllowAllApprovalGate(),
        )
        result = engine.run("demo", {"text": "hi"})
        assert result.status == "succeeded"
        assert result.steps[0].approval is not None
        assert result.steps[0].approval["approved"] is True
        assert recorder.calls == [{"text": "hi"}]

    def test_gate_exception_fails_closed(self) -> None:
        class _BrokenGate:
            def check(self, request: Any) -> ApprovalDecision:
                raise RuntimeError("queue offline")

        recorder = _Recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(recorder))
        skill = _skill(
            steps=[
                SkillStep(id="send", capability="echo", risk_level="high", input={})
            ],
        )
        result = _engine(
            skill, capabilities=capabilities, approval_gate=_BrokenGate(),
        ).run("demo", {"text": "hi"})
        assert result.status == "approval_required"
        assert "queue offline" in (result.steps[0].approval or {}).get("reason", "")
        assert recorder.calls == []

    def test_static_denied_gate(self) -> None:
        recorder = _Recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(recorder))
        skill = _skill(
            steps=[
                SkillStep(id="send", capability="echo", risk_level="high", input={})
            ],
        )
        engine = _engine(
            skill,
            capabilities=capabilities,
            approval_gate=StaticApprovalGate(approved=False, reason="no"),
        )
        result = engine.run("demo", {"text": "hi"})
        assert result.status == "approval_required"
        assert recorder.calls == []

    def test_permission_is_enforced(self) -> None:
        recorder = _Recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(recorder))
        skill = _skill(permissions=("tasks:write",))
        engine = _engine(skill, capabilities=capabilities)
        user = {
            "username": "u",
            "permissions": ["tasks:read"],
            "roles": ["employee"],
            "is_superuser": False,
        }
        with pytest.raises(SkillPermissionError) as excinfo:
            engine.run("demo", {"text": "hi"}, user=user)
        assert excinfo.value.details["missing"] == ["tasks:write"]
        assert recorder.calls == []

        result = engine.run(
            "demo",
            {"text": "hi"},
            user={"username": "root", "is_superuser": True},
        )
        assert result.ok is True

    def test_anonymous_callers_keep_legacy_behaviour(self) -> None:
        recorder = _Recorder()
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(recorder))
        skill = _skill(permissions=("tasks:write",))
        result = _engine(skill, capabilities=capabilities).run(
            "demo", {"text": "hi"},
        )
        assert result.ok is True

    def test_optional_failure_marks_partial_and_continues(self) -> None:
        calls: list[str] = []

        def flaky() -> CapabilityResult:
            raise RuntimeError("boom")

        def good() -> dict[str, Any]:
            calls.append("good")
            return {"ok": True}

        capabilities = CapabilityRegistry()
        capabilities.register("flaky", CallableCapabilityProvider(flaky))
        capabilities.register("good", CallableCapabilityProvider(good))
        skill = _skill(
            steps=[
                SkillStep(
                    id="optional",
                    capability="flaky",
                    required=False,
                    on_error="skip",
                    input={},
                ),
                SkillStep(id="ok", capability="good", input={}),
            ],
        )
        result = _engine(skill, capabilities=capabilities).run(
            "demo", {"text": "hi"},
        )
        assert result.status == "partial"
        assert result.ok is False
        assert result.steps[0].status == "failed"
        assert result.steps[1].status == "succeeded"
        assert calls == ["good"]

    def test_required_failure_stops_execution(self) -> None:
        calls: list[str] = []

        def bad() -> CapabilityResult:
            return CapabilityResult(ok=False, error="database offline")

        def good() -> dict[str, Any]:
            calls.append("good")
            return {}

        capabilities = CapabilityRegistry()
        capabilities.register("bad", CallableCapabilityProvider(bad))
        capabilities.register("good", CallableCapabilityProvider(good))
        skill = _skill(
            steps=[
                SkillStep(id="bad", capability="bad", input={}),
                SkillStep(id="good", capability="good", input={}),
            ],
        )
        result = _engine(skill, capabilities=capabilities).run(
            "demo", {"text": "hi"},
        )
        assert result.status == "failed"
        assert result.ok is False
        assert "database offline" in (result.error or "")
        assert calls == []

    def test_unresolvable_reference_fails_step(self) -> None:
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(lambda: {}))
        skill = _skill(
            steps=[
                SkillStep(
                    id="second",
                    capability="echo",
                    input={"value": {"$step": "first", "path": "x"}},
                )
            ],
        )
        result = _engine(skill, capabilities=capabilities).run(
            "demo", {"text": "hi"},
        )
        assert result.status == "failed"
        assert "reference to step 'first'" in (result.steps[0].error or "")

    def test_audit_redacts_sensitive_input(self) -> None:
        capabilities = CapabilityRegistry()
        capabilities.register("echo", CallableCapabilityProvider(lambda **kw: kw))
        skill = _skill(
            steps=[
                SkillStep(
                    id="echo",
                    capability="echo",
                    input={"password": {"$input": "text"}},
                )
            ],
            input_schema={"type": "object", "properties": {"text": {"type": "string"}}},
        )
        engine = _engine(skill, capabilities=capabilities)
        engine.run("demo", {"text": "s3cret"})
        step_record = engine.audit_log[-2]
        summary = engine.audit_log[-1]
        assert step_record["step_id"] == "echo"
        assert step_record["input"]["password"] == "***"
        assert summary["metadata"]["summary"] is True
        assert summary["status"] == "succeeded"

    def test_disabled_engine_is_inert(self) -> None:
        registry = SkillRegistry()
        registry.register(_skill())
        engine = SkillEngine(
            registry,
            CapabilityRegistry(),
            SkillSettings(enabled=False),
        )
        assert engine.list_skills() == []
        with pytest.raises(SkillDisabledError):
            engine.run("demo", {"text": "hi"})

    def test_max_steps_is_enforced(self) -> None:
        skill = _skill(
            steps=[
                SkillStep(id="one", capability="echo", input={}),
                SkillStep(id="two", capability="echo", input={}),
            ],
        )
        engine = _engine(
            skill,
            settings=SkillSettings(enabled=True, max_steps=1),
        )
        with pytest.raises(SkillValidationError):
            engine.run("demo", {"text": "hi"})
