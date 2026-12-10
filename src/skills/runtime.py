"""Runtime wiring for the Skill Center (Phase 3.2).

Builds the built-in skills plus the real capability providers from environment
variables.  The API layer (Phase 3.3) caches one engine per process and rebuilds
it when the ``skills`` settings change, mirroring the MCP tool center.
"""

from __future__ import annotations

import os
from typing import Any

from src.core.config_loader import SkillSettings, get_settings
from src.skills.approval import ApprovalGate
from src.skills.approval_queue import (
    QueueApprovalGate,
    get_approval_queue,
    reset_approval_queue,
)
from src.skills.builtin import build_builtin_registry
from src.skills.capabilities import CallableCapabilityProvider, CapabilityRegistry
from src.skills.engine import SkillEngine
from src.skills.providers import (
    AnalysisProvider,
    CalendarProvider,
    ChartProvider,
    EmailProvider,
    MetricsVerificationProvider,
    ReportProvider,
    SqlQueryProvider,
    TaskOverdueProvider,
    TasksProvider,
    TextRenderProvider,
)
from src.skills.registry import SkillRegistry

__all__ = [
    "build_default_capabilities",
    "build_default_engine",
    "build_default_registry",
    "get_skill_engine",
    "reset_skill_engine",
]

_engine: SkillEngine | None = None
_engine_settings: SkillSettings | None = None


def _env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value is not None:
        return value
    # Prefix fallback keeps a single configuration surface for deployments that
    # already configured the MCP adapters.
    fallback = name.replace("EAE_SKILL_", "EAE_MCP_")
    if fallback != name:
        return os.environ.get(fallback, default)
    return default


def _float_env(name: str, default: float) -> float:
    try:
        return max(1.0, float(_env(name, str(default))))
    except ValueError:
        return default


def _bool_env(name: str, default: bool) -> bool:
    text = _env(name, "").strip().lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "on"}


def build_default_registry() -> SkillRegistry:
    return build_builtin_registry()


def build_default_capabilities() -> CapabilityRegistry:
    """Register every built-in capability with real implementations."""
    capabilities = CapabilityRegistry()
    capabilities.register("sql.query", SqlQueryProvider())
    capabilities.register("analysis.compute", AnalysisProvider())
    capabilities.register("chart.build", ChartProvider())
    capabilities.register("report.assemble", ReportProvider())
    capabilities.register("verification.check", MetricsVerificationProvider())
    capabilities.register("text.render", TextRenderProvider())

    tasks = TasksProvider(
        base_url=_env("EAE_SKILL_TASKS_API"),
        token=_env("EAE_SKILL_TASKS_TOKEN"),
        timeout=_float_env("EAE_SKILL_TASKS_TIMEOUT", 15.0),
    )
    capabilities.register(
        "tasks.list",
        CallableCapabilityProvider(lambda **kwargs: tasks.list_tasks(**kwargs)),
    )
    capabilities.register(
        "tasks.create",
        CallableCapabilityProvider(lambda **kwargs: tasks.create_task(**kwargs)),
    )
    capabilities.register("tasks.overdue", TaskOverdueProvider())

    calendar = CalendarProvider(
        base_url=_env("EAE_SKILL_CALENDAR_URL"),
        token=_env("EAE_SKILL_CALENDAR_TOKEN"),
        timeout=_float_env("EAE_SKILL_CALENDAR_TIMEOUT", 15.0),
    )
    capabilities.register(
        "calendar.list",
        CallableCapabilityProvider(lambda **kwargs: calendar.list_events(**kwargs)),
    )
    capabilities.register(
        "calendar.create",
        CallableCapabilityProvider(lambda **kwargs: calendar.create_event(**kwargs)),
    )

    email = EmailProvider(
        host=_env("EAE_SKILL_EMAIL_HOST"),
        port=int(_env("EAE_SKILL_EMAIL_PORT", "587") or 587),
        user=_env("EAE_SKILL_EMAIL_USER"),
        password=_env("EAE_SKILL_EMAIL_PASSWORD"),
        sender=_env("EAE_SKILL_EMAIL_FROM"),
        tls=_bool_env("EAE_SKILL_EMAIL_TLS", True),
        timeout=_float_env("EAE_SKILL_EMAIL_TIMEOUT", 15.0),
    )
    capabilities.register("email.send", email)
    return capabilities


def build_default_engine(
    settings: SkillSettings | None = None,
    *,
    registry: SkillRegistry | None = None,
    capabilities: CapabilityRegistry | None = None,
    approval_gate: ApprovalGate | None = None,
    audit_sink: Any = None,
) -> SkillEngine:
    return SkillEngine(
        registry or build_default_registry(),
        capabilities or build_default_capabilities(),
        settings or get_settings().skills,
        approval_gate=approval_gate or QueueApprovalGate(get_approval_queue()),
        audit_sink=audit_sink,
    )


def get_skill_engine() -> SkillEngine:
    """Process-wide engine, rebuilt when the ``skills`` settings change."""
    global _engine, _engine_settings
    settings = get_settings().skills
    if _engine is None or _engine_settings != settings:
        _engine = build_default_engine(settings)
        _engine_settings = settings
    return _engine


def reset_skill_engine() -> None:
    """Drop the cached engine (tests / configuration reload)."""
    global _engine, _engine_settings
    _engine = None
    _engine_settings = None
    reset_approval_queue()
