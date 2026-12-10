"""Versioned skill registry (Phase 3.1).

The registry is the single source of truth for *which* skill versions may run.
Only ``published`` versions are returned by default; drafts / deprecated
versions are visible to admin tooling via ``include_unpublished``.  ``disabled``
versions never run, even when explicitly requested.
"""

from __future__ import annotations

import re
import time
from typing import Any

from src.skills.errors import (
    SkillDisabledError,
    SkillNotFoundError,
    SkillValidationError,
)
from src.skills.models import SkillDefinition
from src.skills.validation import check_schema

__all__ = ["SkillRegistry"]


class SkillRegistry:
    """Name -> version -> definition, with lifecycle transitions."""

    def __init__(self, *, clock: Any = time.time) -> None:
        self._clock = clock
        self._records: dict[str, dict[str, SkillDefinition]] = {}

    # -- registration -------------------------------------------------------

    def register(
        self,
        skill: SkillDefinition,
        *,
        replace: bool = False,
    ) -> SkillDefinition:
        """Register one skill version.

        The input / output schemas are checked here so an invalid contract can
        never reach the execution engine.  Re-registering the same
        ``name@version`` requires ``replace=True`` (configuration reloads).
        """
        check_schema(skill.input_schema)
        check_schema(skill.output_schema)

        versions = self._records.setdefault(skill.name, {})
        existing = versions.get(skill.version)
        if existing is not None and not replace:
            raise SkillValidationError(
                f"skill {skill.qualified_name} is already registered",
                details={"skill": skill.name, "version": skill.version},
            )
        now = float(self._clock())
        if not skill.created_at:
            skill.created_at = now
        if skill.status == "published" and not skill.published_at:
            skill.published_at = now
        versions[skill.version] = skill
        return skill

    def unregister(self, name: str, version: str | None = None) -> int:
        """Remove one version (or every version when ``version`` is None)."""
        versions = self._records.get(name)
        if not versions:
            return 0
        if version is None:
            count = len(versions)
            self._records.pop(name, None)
            return count
        removed = 1 if versions.pop(version, None) is not None else 0
        if not versions:
            self._records.pop(name, None)
        return removed

    def clear(self) -> None:
        self._records.clear()

    # -- lookup -------------------------------------------------------------

    def get(
        self,
        name: str,
        version: str | None = None,
        *,
        include_unpublished: bool = False,
    ) -> SkillDefinition:
        versions = self._records.get(name)
        if not versions:
            raise SkillNotFoundError(
                f"skill {name!r} is not registered",
                details={"skill": name, "available": []},
            )

        if version is not None:
            skill = versions.get(version)
            if skill is None:
                raise SkillNotFoundError(
                    f"skill {name!r} has no version {version!r}",
                    details={"skill": name, "available": sorted(versions, reverse=True)},
                )
        else:
            skill = self._latest(versions, include_unpublished=include_unpublished)
            if skill is None:
                raise SkillNotFoundError(
                    f"skill {name!r} has no published version",
                    details={"skill": name, "available": sorted(versions, reverse=True)},
                )

        if skill.status == "disabled":
            raise SkillDisabledError(
                f"skill {skill.qualified_name} is disabled",
                details={"skill": name, "version": skill.version},
            )
        if skill.status != "published" and not include_unpublished:
            raise SkillNotFoundError(
                f"skill {skill.qualified_name} is not published "
                f"(status={skill.status})",
                details={
                    "skill": name,
                    "version": skill.version,
                    "status": skill.status,
                },
            )
        return skill

    def list(self, *, include_unpublished: bool = False) -> list[SkillDefinition]:
        """Latest runnable version per skill name, sorted by name."""
        result: list[SkillDefinition] = []
        for name in sorted(self._records):
            skill = self._latest(
                self._records[name], include_unpublished=include_unpublished,
            )
            if skill is not None:
                result.append(skill)
        return result

    def versions(self, name: str) -> list[SkillDefinition]:
        """Every registered version of ``name``, newest first."""
        versions = self._records.get(name) or {}
        return sorted(
            versions.values(),
            key=lambda skill: _version_key(skill.version),
            reverse=True,
        )

    def names(self) -> list[str]:
        return sorted(self._records)

    def __len__(self) -> int:
        return sum(len(versions) for versions in self._records.values())

    # -- lifecycle ----------------------------------------------------------

    def publish(self, name: str, version: str | None = None) -> SkillDefinition:
        skill = self._select(name, version)
        skill.status = "published"
        skill.published_at = float(self._clock())
        skill.deprecated_at = 0.0
        return skill

    def deprecate(self, name: str, version: str | None = None) -> SkillDefinition:
        skill = self._select(name, version)
        if skill.status == "disabled":
            raise SkillDisabledError(f"skill {skill.qualified_name} is disabled")
        skill.status = "deprecated"
        skill.deprecated_at = float(self._clock())
        return skill

    def disable(self, name: str, version: str | None = None) -> SkillDefinition:
        skill = self._select(name, version)
        skill.status = "disabled"
        return skill

    def _select(self, name: str, version: str | None) -> SkillDefinition:
        versions = self._records.get(name)
        if not versions:
            raise SkillNotFoundError(f"skill {name!r} is not registered")
        if version is not None:
            skill = versions.get(version)
            if skill is None:
                raise SkillNotFoundError(
                    f"skill {name!r} has no version {version!r}",
                )
            return skill
        return next(iter(self.versions(name)))

    # -- helpers ------------------------------------------------------------

    @staticmethod
    def _latest(
        versions: dict[str, SkillDefinition],
        *,
        include_unpublished: bool,
    ) -> SkillDefinition | None:
        candidates = [
            skill
            for skill in versions.values()
            if include_unpublished or skill.status == "published"
        ]
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda skill: (_version_key(skill.version), skill.created_at),
        )


def _version_key(version: str) -> tuple[Any, ...]:
    """Semver-ish sort key without adding a ``packaging`` dependency."""
    parts = [part for part in re.split(r"[.\-+_]", version) if part]
    key: list[tuple[int, Any]] = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part.lower()))
    return tuple(key)
