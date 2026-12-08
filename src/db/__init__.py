"""PostgreSQL infrastructure package (Phase 1.1 / 1.2).

Public surface used by the API health check and the Task / Report routes::

    from src.db import Base, Database, get_database, session_scope, database_health
    from src.db.repositories import get_task_repository, get_report_repository

Phase 1.1 provides the connection / migration baseline; Phase 1.2 adds the
``tasks`` and ``reports`` persistence repositories.  Neither phase exposes a
business service layer beyond the route-facing repositories.
"""

from src.db.base import Base
from src.db.database import (
    Database,
    database_health,
    get_database,
    reset_database,
    session_scope,
)
from src.db.models import (
    AuditRecord,
    AuthSessionRecord,
    DepartmentRecord,
    PermissionRecord,
    ReportRecord,
    RolePermissionRecord,
    RoleRecord,
    SystemMetadata,
    TaskRecord,
    UserRecord,
    UserRoleRecord,
)

__all__ = [
    "AuditRecord",
    "AuthSessionRecord",
    "Base",
    "Database",
    "DepartmentRecord",
    "PermissionRecord",
    "ReportRecord",
    "RolePermissionRecord",
    "RoleRecord",
    "SystemMetadata",
    "TaskRecord",
    "UserRecord",
    "UserRoleRecord",
    "database_health",
    "get_database",
    "reset_database",
    "session_scope",
]
