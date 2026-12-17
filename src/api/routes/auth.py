"""API routes: local authentication (Phase 1.6).

- POST /api/auth/login    - username / password → opaque bearer token
- GET  /api/auth/me       - current user projection (roles + permissions)
- GET  /api/auth/status   - public auth mode + caller probe (Phase 7.3)
- POST /api/auth/refresh  - rotate a valid token
- POST /api/auth/logout   - revoke the presented token (server-enforced)

Tokens are random opaque strings; only their SHA-256 hashes are stored in
PostgreSQL.  No JWT / crypto dependency is introduced.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Header, HTTPException, status
from pydantic import BaseModel, Field

from src.auth import service
from src.auth.dependencies import AuthenticatedUser, CurrentUser, bearer_token

logger = logging.getLogger("eae.api.auth")

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class UserOut(BaseModel):
    id: str
    username: str
    email: str | None = None
    display_name: str = ""
    department_id: str | None = None
    status: str = "active"
    is_superuser: bool = False
    roles: list[str] = []
    permissions: list[str] = []


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_at: str
    user: UserOut


class LogoutOut(BaseModel):
    revoked: bool


class AuthStatusOut(BaseModel):
    """Capability probe for the SPA (Phase 7.3).

    The workbench has no build-time knowledge of ``EAE_AUTH_MODE``; this
    endpoint lets it choose between "open demo" and "redirect to /login"
    without inferring the mode from a scattering of 401s.
    """

    mode: str
    required: bool
    authenticated: bool
    user: UserOut | None = None


def _ttl_minutes() -> int:
    from src.core.config_loader import get_settings

    return max(1, get_settings().auth.access_ttl_minutes)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _token_response(
    token: str, user: dict[str, Any], expires_at: datetime,
) -> TokenOut:
    return TokenOut(
        access_token=token,
        expires_at=_iso(expires_at),
        user=UserOut(**user),
    )


def _database_error(exc: Exception) -> HTTPException:
    logger.warning("auth database unavailable", exc_info=True)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=(
            "authentication database is unavailable; configure PostgreSQL "
            "and run the migrations"
        ),
    )


@router.post("/login", response_model=TokenOut)
def login(payload: LoginRequest) -> TokenOut:
    """Verify credentials and issue an opaque bearer token."""
    try:
        user = service.authenticate(payload.username, payload.password)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid username or password",
                headers={"WWW-Authenticate": "Bearer"},
            )
        token, expires_at = service.create_session(user["id"], _ttl_minutes())
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - database / configuration failure
        raise _database_error(exc) from exc
    return _token_response(token, user, expires_at)


@router.get("/me", response_model=UserOut)
def me(user: AuthenticatedUser) -> UserOut:
    """Return the authenticated caller's projection."""
    return UserOut(**user)


@router.get("/status", response_model=AuthStatusOut)
def auth_status(user: CurrentUser = None) -> AuthStatusOut:
    """Public auth probe: active mode plus the current caller (if any).

    Never requires a token, in any mode, so the login page can render before
    anyone is authenticated.  It exposes no secrets: the mode is already
    documented in ``.env.example`` and ``user`` is the caller's own identity.
    """
    from src.core.config_loader import get_settings

    mode = get_settings().auth.mode
    return AuthStatusOut(
        mode=mode,
        required=mode == "required",
        authenticated=user is not None,
        user=UserOut(**user) if user else None,
    )


@router.post("/refresh", response_model=TokenOut)
def refresh(
    authorization: str | None = Header(default=None),
) -> TokenOut:
    """Rotate a valid token; the old token is revoked immediately."""
    token = bearer_token(authorization)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="a valid bearer token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        rotated = service.refresh_session(token, _ttl_minutes())
    except Exception as exc:  # noqa: BLE001 - database / configuration failure
        raise _database_error(exc) from exc
    if rotated is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="token is invalid, expired or revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )
    new_token_value, user, expires_at = rotated
    return _token_response(new_token_value, user, expires_at)


@router.post("/logout", response_model=LogoutOut)
def logout(
    _user: AuthenticatedUser,
    authorization: str | None = Header(default=None),
) -> LogoutOut:
    """Revoke the presented token; a repeat call is a no-op."""
    token = bearer_token(authorization)
    try:
        revoked = service.revoke_token(token or "")
    except Exception as exc:  # noqa: BLE001 - database / configuration failure
        raise _database_error(exc) from exc
    return LogoutOut(revoked=revoked)


__all__ = ["router"]
