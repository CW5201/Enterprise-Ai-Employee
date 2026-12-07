"""PostgreSQL infrastructure package (Phase 1.1).

Public surface used by the API health check and (later) repositories::

    from src.db import Base, Database, get_database, session_scope, database_health

No business repository is implemented in this phase.
"""

from src.db.base import Base
from src.db.database import (
    Database,
    database_health,
    get_database,
    reset_database,
    session_scope,
)
from src.db.models import SystemMetadata

__all__ = [
    "Base",
    "Database",
    "SystemMetadata",
    "database_health",
    "get_database",
    "reset_database",
    "session_scope",
]
