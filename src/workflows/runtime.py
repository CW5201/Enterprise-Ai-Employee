"""Runtime wiring for resumable workflows (Phase 4.2).

Caches one registry / store / runner per process and rebuilds them when the
``workflows`` settings change, mirroring the Skill Center.  The runner reuses the
process-wide skill engine (so approvals share the same queue) and falls back to
the in-memory store / checkpointer when PostgreSQL is not configured.
"""

from __future__ import annotations

import logging

from src.core.config_loader import WorkflowSettings, get_settings
from src.skills.approval_queue import get_approval_queue
from src.skills.runtime import get_skill_engine
from src.workflows.builtin import build_builtin_workflow_registry
from src.workflows.models import WorkflowRegistry
from src.workflows.runner import WorkflowRunner
from src.workflows.store import (
    InMemoryWorkflowRepository,
    PostgresWorkflowRepository,
    WorkflowRepository,
)

logger = logging.getLogger("eae.workflows.runtime")

__all__ = [
    "build_workflow_store",
    "get_workflow_registry",
    "get_workflow_runner",
    "reset_workflow_runtime",
]

_registry: WorkflowRegistry | None = None
_runner: WorkflowRunner | None = None
_runner_key: tuple[object, ...] | None = None


def build_workflow_store(
    settings: WorkflowSettings | None = None,
) -> WorkflowRepository:
    """Choose the run/event backend from configuration (never at import time)."""
    workflows = settings or get_settings().workflows
    if workflows.store == "postgres":
        if get_settings().database.configured:
            return PostgresWorkflowRepository()
        logger.warning(
            "workflows.store=postgres but PostgreSQL is not configured; "
            "using the in-memory workflow store",
        )
    elif workflows.store != "memory":
        logger.warning(
            "unknown workflows.store=%r; using memory (valid: memory, postgres)",
            workflows.store,
        )
    return InMemoryWorkflowRepository()


def get_workflow_registry() -> WorkflowRegistry:
    """Process-wide workflow definition registry."""
    global _registry
    if _registry is None:
        _registry = build_builtin_workflow_registry()
    return _registry


def get_workflow_runner() -> WorkflowRunner:
    """Process-wide workflow runner, rebuilt when settings change."""
    global _runner, _runner_key
    settings = get_settings().workflows
    if not settings.enabled:
        # Still build a runner so the route can answer 503 deterministically;
        # the route checks ``enabled`` before doing any work.
        pass
    skill_settings = get_settings().skills
    key: tuple[object, ...] = (
        settings.enabled,
        settings.store,
        settings.checkpointer,
        settings.max_steps,
        settings.event_limit,
        skill_settings.enabled,
        skill_settings.approval_store,
        skill_settings.four_eyes,
        skill_settings.approval_expiry_seconds,
    )
    if _runner is None or _runner_key != key:
        if not skill_settings.enabled:
            logger.warning(
                "workflows are enabled but the Skill Center is disabled; "
                "workflow steps will report skill_disabled",
            )
        _runner = WorkflowRunner(
            build_workflow_store(settings),
            get_workflow_registry(),
            get_skill_engine(),
            get_approval_queue(),
            settings,
        )
        _runner_key = key
    return _runner


def reset_workflow_runtime() -> None:
    """Drop the cached registry / runner (tests / configuration reload)."""
    global _registry, _runner, _runner_key
    _registry = None
    _runner = None
    _runner_key = None
