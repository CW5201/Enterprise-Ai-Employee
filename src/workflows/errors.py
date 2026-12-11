"""Workflow errors (Phase 4.2).

Kept separate from :mod:`src.core.exceptions` so workflow failures carry
HTTP-mappable codes without growing the core exception catalogue.  All of them
derive from :class:`src.core.exceptions.AppError`, so the API layer can reuse
the existing error envelope.
"""

from __future__ import annotations

from src.core.exceptions import AppError

__all__ = [
    "WorkflowConflictError",
    "WorkflowDisabledError",
    "WorkflowError",
    "WorkflowNotFoundError",
    "WorkflowResumeError",
    "WorkflowValidationError",
]


class WorkflowError(AppError):
    """Base class for workflow failures."""

    code = "workflow_error"


class WorkflowDisabledError(WorkflowError):
    """The workflow center is disabled by configuration."""

    code = "workflow_disabled"


class WorkflowNotFoundError(WorkflowError):
    """No workflow definition / run matches the requested key or id."""

    code = "workflow_not_found"


class WorkflowValidationError(WorkflowError):
    """A workflow definition or run input is invalid."""

    code = "workflow_validation_error"


class WorkflowConflictError(WorkflowError):
    """The run is already in a state that forbids the requested transition."""

    code = "workflow_conflict"


class WorkflowResumeError(WorkflowError):
    """The run cannot be resumed (missing checkpoint / not waiting)."""

    code = "workflow_resume_error"
