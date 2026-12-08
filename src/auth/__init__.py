"""Local auth / RBAC foundation (Phase 1.6).

The package is intentionally dependency-free beyond the standard library and
the project's existing SQLAlchemy / PostgreSQL stack.  Enforcement is opt-in
through ``EAE_AUTH_MODE`` so existing deployments keep the open API.
"""

from src.auth.security import hash_password, hash_token, new_token, verify_password

__all__ = ["hash_password", "hash_token", "new_token", "verify_password"]
