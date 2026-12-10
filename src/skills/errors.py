"""Skill Center errors (Phase 3.1).

Kept separate from :mod:`src.core.exceptions` so skill failures carry
HTTP-mappable codes without growing the core exception catalogue.  All of them
derive from :class:`src.core.exceptions.AppError` so the API layer can reuse
the existing error envelope.
"""

from __future__ import annotations

from typing import Any

from src.core.exceptions import AppError

__all__ = [
    "SkillApprovalRequired",
    "SkillDependencyError",
    "SkillDisabledError",
    "SkillError",
    "SkillNotFoundError",
    "SkillPermissionError",
    "SkillValidationError",
]


class SkillError(AppError):
    """Base class for Enterprise Skill Center failures."""

    code = "skill_error"


class SkillDisabledError(SkillError):
    """The skill center is disabled by configuration."""

    code = "skill_disabled"


class SkillNotFoundError(SkillError):
    """No runnable skill matches the requested name / version."""

    code = "skill_not_found"


class SkillValidationError(SkillError):
    """Skill definition or run input failed validation.

    ``details["errors"]`` always carries a list of
    ``{"path", "message", "validator"}`` entries for the caller.
    """

    code = "skill_validation_error"

    def __init__(
        self,
        message: str,
        *,
        errors: list[dict[str, Any]] | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        payload = dict(details or {})
        payload["errors"] = list(errors or [])
        super().__init__(message, details=payload)


class SkillPermissionError(SkillError):
    """The caller may not run this skill."""

    code = "skill_permission_denied"


class SkillDependencyError(SkillError):
    """A required capability has not been registered."""

    code = "skill_dependency_missing"


class SkillApprovalRequired(SkillError):
    """A high-risk step needs an approval that no engine has granted yet."""

    code = "skill_approval_required"
