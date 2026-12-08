"""FastAPI dependencies for the local auth / RBAC foundation (Phase 1.6).

Three enforcement levels are supported through ``EAE_AUTH_MODE``:

- ``off``      — anonymous requests pass; tokens are still resolved when sent so
                 ``/api/auth/me`` and friends keep working.
- ``optional`` — anonymous requests pass, but an authenticated caller is held to
                 its permissions.
- ``required`` — every protected route needs a valid bearer token.

Permissions are checked only when a user is present, except in ``required``
mode where a missing user is already a 401.  This keeps the default (``off``)
behaviour identical to the pre-Phase-1.6 open API.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, status

from src.auth import service
from src.core.config_loader import get_settings

logger = logging.getLogger("eae.api.auth")

__all__ = [
    "AuthenticatedUser",
    "CurrentUser",
    "bearer_token",
    "get_current_user",
    "require_authenticated",
    "require_permission",
    "require_user",
]


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def bearer_token(authorization: str | None) -> str | None:
    """Extract a bearer token from an ``Authorization`` header value."""
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return None
    token = value.strip()
    return token or None


def get_current_user(
    authorization: str | None = Header(default=None),
) -> dict[str, Any] | None:
    """Resolve the caller from a bearer token, or ``None`` when anonymous.

    A malformed / expired / revoked token resolves to ``None`` here; the
    ``require_*`` dependencies decide whether that is an error.  Database
    problems are logged and treated as anonymous so a broken auth database
    cannot take down every route (``required`` mode still rejects).
    """
    token = bearer_token(authorization)
    if not token:
        return None
    try:
        return service.resolve_token(token)
    except Exception:  # noqa: BLE001 - never 500 from token resolution
        logger.warning("auth token could not be resolved", exc_info=True)
        return None


CurrentUser = Annotated[dict[str, Any] | None, Depends(get_current_user)]


def require_authenticated(
    user: CurrentUser,
) -> dict[str, Any] | None:
    """Reject anonymous requests only when ``EAE_AUTH_MODE=required``."""
    if user is None and get_settings().auth.mode == "required":
        raise _unauthorized("authentication required")
    return user


def require_user(
    user: CurrentUser,
) -> dict[str, Any]:
    """Require a valid bearer token regardless of ``EAE_AUTH_MODE``."""
    if user is None:
        raise _unauthorized("a valid bearer token is required")
    return user


AuthenticatedUser = Annotated[dict[str, Any], Depends(require_user)]


def require_permission(code: str):
    """Build a dependency enforcing one permission code.

    - ``off`` / ``optional`` + anonymous → allowed (legacy open behaviour)
    - authenticated user without the permission → 403
    - ``required`` + anonymous → 401
    - superusers bypass the permission set, never token validation
    """

    def _dependency(
        user: CurrentUser,
    ) -> dict[str, Any] | None:
        if user is None:
            if get_settings().auth.mode == "required":
                raise _unauthorized("authentication required")
            return None
        if user.get("is_superuser"):
            return user
        permissions = user.get("permissions") or []
        if code not in permissions:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"missing permission: {code}",
            )
        return user

    return _dependency
