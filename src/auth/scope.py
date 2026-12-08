"""Department data-scope helpers (Phase 1.8).

The API keeps its legacy behaviour for anonymous callers (``EAE_AUTH_MODE``
``off`` / ``optional``): no department filter is applied.  Once a caller is
authenticated, records are narrowed to that user's department unless the user
is a superuser, holds the ``admin`` role, or carries the optional
``data:read_all`` permission.

Records written before an account had a department (or while the API was fully
anonymous) keep ``department_id = NULL``.  A department-scoped user does not
see those rows; an administrator still can.  Denying un-attributed data is the
safe default and matches the audit plan's "no mapping → deny" rule.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = [
    "CROSS_DEPARTMENT_PERMISSION",
    "DataScope",
    "can_cross_departments",
    "department_for_write",
]

CROSS_DEPARTMENT_PERMISSION = "data:read_all"


def can_cross_departments(user: dict[str, Any] | None) -> bool:
    """Whether the user may read records from every department."""
    if not user:
        return False
    if user.get("is_superuser"):
        return True
    roles = user.get("roles") or []
    if "admin" in roles:
        return True
    return CROSS_DEPARTMENT_PERMISSION in (user.get("permissions") or [])


@dataclass(frozen=True)
class DataScope:
    """Resolved read scope for one request."""

    isolated: bool = False
    department_id: str | None = None

    @classmethod
    def for_user(cls, user: dict[str, Any] | None) -> DataScope:
        if not user or can_cross_departments(user):
            return cls()
        return cls(isolated=True, department_id=user.get("department_id"))

    def allows(self, record: dict[str, Any]) -> bool:
        """Whether one stored record is visible under this scope."""
        if not self.isolated:
            return True
        return record.get("department_id") == self.department_id


def department_for_write(user: dict[str, Any] | None) -> str | None:
    """Department stamped on a new record written by this caller.

    Even administrators stamp their own department; they can read across
    departments but the record still records where it was produced.  Anonymous
    writes stay ``None`` for backwards compatibility.
    """
    if not user:
        return None
    return user.get("department_id")
