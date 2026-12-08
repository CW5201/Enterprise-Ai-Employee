"""Local auth / RBAC service (Phase 1.6).

All functions use the process-wide :func:`session_scope`, so they share the
same PostgreSQL configuration as the Task / Report / Audit repositories.  The
API layer stays thin; this module owns password verification, opaque session
tokens, role/permission resolution and the idempotent development seed.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select

from src.auth.security import hash_password, hash_token, new_token, verify_password
from src.db.database import session_scope
from src.db.models import (
    AuthSessionRecord,
    DepartmentRecord,
    PermissionRecord,
    RolePermissionRecord,
    RoleRecord,
    UserRecord,
    UserRoleRecord,
)

__all__ = [
    "DEFAULT_PERMISSIONS",
    "DEFAULT_ROLES",
    "authenticate",
    "create_session",
    "ensure_department",
    "ensure_user",
    "refresh_session",
    "resolve_token",
    "revoke_token",
    "revoke_user_sessions",
    "seed_defaults",
]

# resource, action, description
DEFAULT_PERMISSIONS: dict[str, tuple[str, str, str]] = {
    "tasks:read": ("tasks", "read", "Read task history"),
    "tasks:write": ("tasks", "write", "Submit tasks"),
    "reports:read": ("reports", "read", "Read / download reports"),
    "audit:read": ("audit", "read", "Read the tool-call audit ledger"),
    "admin:users": ("admin", "users", "Manage users and roles"),
}

DEFAULT_ROLES: dict[str, tuple[str, str, list[str]]] = {
    "admin": (
        "Administrator",
        "Full access, including user management and audit",
        list(DEFAULT_PERMISSIONS),
    ),
    "auditor": (
        "Auditor",
        "Read-only access to tasks, reports and audit",
        ["tasks:read", "reports:read", "audit:read"],
    ),
    "employee": (
        "Employee",
        "Submit tasks and read own-visible history",
        ["tasks:read", "tasks:write", "reports:read"],
    ),
}


def _user_dict(session: Any, user: UserRecord) -> dict[str, Any]:
    role_codes = session.scalars(
        select(RoleRecord.code)
        .join(UserRoleRecord, UserRoleRecord.role_id == RoleRecord.id)
        .where(UserRoleRecord.user_id == user.id)
    ).all()
    permission_codes = session.scalars(
        select(PermissionRecord.code)
        .join(
            RolePermissionRecord,
            RolePermissionRecord.permission_id == PermissionRecord.id,
        )
        .join(UserRoleRecord, UserRoleRecord.role_id == RolePermissionRecord.role_id)
        .where(UserRoleRecord.user_id == user.id)
    ).all()
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "display_name": user.display_name,
        "department_id": user.department_id,
        "status": user.status,
        "is_superuser": user.is_superuser,
        "roles": sorted(set(role_codes)),
        "permissions": sorted(set(permission_codes)),
    }


def _permission_row(session: Any, code: str) -> PermissionRecord:
    row = session.scalar(
        select(PermissionRecord).where(PermissionRecord.code == code)
    )
    if row is not None:
        return row
    resource, action, description = DEFAULT_PERMISSIONS.get(
        code, (code.split(":", 1)[0], code.split(":", 1)[-1], ""),
    )
    row = PermissionRecord(
        id=str(uuid.uuid4()),
        code=code,
        resource=resource,
        action=action,
        description=description,
    )
    session.add(row)
    session.flush()
    return row


def _role_row(session: Any, code: str) -> RoleRecord:
    row = session.scalar(select(RoleRecord).where(RoleRecord.code == code))
    if row is not None:
        return row
    name, description, _ = DEFAULT_ROLES.get(
        code, (code.title(), "", []),
    )
    row = RoleRecord(
        id=str(uuid.uuid4()),
        code=code,
        name=name,
        description=description,
        is_system=code in DEFAULT_ROLES,
    )
    session.add(row)
    session.flush()
    return row


def ensure_department(code: str = "default", name: str = "Default") -> str:
    """Return the department id, creating it when absent."""
    with session_scope() as session:
        row = session.scalar(
            select(DepartmentRecord).where(DepartmentRecord.code == code)
        )
        if row is not None:
            return row.id
        row = DepartmentRecord(
            id=str(uuid.uuid4()), code=code, name=name, path=f"/{code}",
        )
        session.add(row)
        session.flush()
        return row.id


def ensure_user(
    username: str,
    password: str,
    *,
    roles: list[str] | None = None,
    email: str | None = None,
    display_name: str = "",
    department_code: str | None = None,
    is_superuser: bool = False,
) -> dict[str, Any]:
    """Create or update a user and attach the given roles (idempotent)."""
    department_id = (
        ensure_department(department_code, department_code.title())
        if department_code
        else None
    )
    with session_scope() as session:
        user = session.scalar(
            select(UserRecord).where(UserRecord.username == username)
        )
        if user is None:
            user = UserRecord(
                id=str(uuid.uuid4()),
                username=username,
                email=email,
                password_hash=hash_password(password),
                display_name=display_name or username,
                department_id=department_id,
                status="active",
                is_superuser=is_superuser,
            )
            session.add(user)
            session.flush()
        else:
            user.email = email or user.email
            user.display_name = display_name or user.display_name
            user.department_id = department_id or user.department_id
            user.is_superuser = is_superuser or user.is_superuser

        for code in roles or []:
            role = _role_row(session, code)
            link = session.get(UserRoleRecord, {"user_id": user.id, "role_id": role.id})
            if link is None:
                session.add(
                    UserRoleRecord(user_id=user.id, role_id=role.id)
                )
        session.flush()
        return _user_dict(session, user)


def seed_defaults(
    *,
    admin_username: str | None = None,
    admin_password: str | None = None,
    admin_email: str | None = None,
) -> dict[str, int]:
    """Create system permissions/roles and (optionally) a seed administrator."""
    with session_scope() as session:
        permissions = {
            code: _permission_row(session, code) for code in DEFAULT_PERMISSIONS
        }
        roles = {
            code: _role_row(session, code) for code in DEFAULT_ROLES
        }
        for code, (_name, _description, perm_codes) in DEFAULT_ROLES.items():
            role = roles[code]
            for perm_code in perm_codes:
                permission = permissions[perm_code]
                link = session.get(
                    RolePermissionRecord,
                    {"role_id": role.id, "permission_id": permission.id},
                )
                if link is None:
                    session.add(
                        RolePermissionRecord(
                            role_id=role.id, permission_id=permission.id,
                        )
                    )
    summary = {
        "permissions": len(DEFAULT_PERMISSIONS),
        "roles": len(DEFAULT_ROLES),
        "admin_created": 0,
    }
    if admin_username and admin_password:
        ensure_user(
            admin_username,
            admin_password,
            roles=["admin"],
            email=admin_email,
            display_name="Administrator",
            department_code="default",
            is_superuser=True,
        )
        summary["admin_created"] = 1
    return summary


def authenticate(username: str, password: str) -> dict[str, Any] | None:
    """Verify credentials and return the user projection, or ``None``."""
    with session_scope() as session:
        user = session.scalar(
            select(UserRecord).where(UserRecord.username == username)
        )
        if user is None or user.status != "active":
            return None
        if not verify_password(password, user.password_hash):
            return None
        user.last_login_at = datetime.now(UTC)
        session.flush()
        return _user_dict(session, user)


def create_session(
    user_id: str, ttl_minutes: int,
) -> tuple[str, datetime]:
    """Issue a new opaque token; only its SHA-256 hash is persisted."""
    token = new_token()
    expires_at = datetime.now(UTC) + timedelta(minutes=max(1, ttl_minutes))
    with session_scope() as session:
        session.add(
            AuthSessionRecord(
                id=str(uuid.uuid4()),
                user_id=user_id,
                token_hash=hash_token(token),
                expires_at=expires_at,
            )
        )
    return token, expires_at


def resolve_token(token: str) -> dict[str, Any] | None:
    """Return the user for a valid, unrevoked, unexpired token."""
    if not token:
        return None
    now = datetime.now(UTC)
    with session_scope() as session:
        auth_session = session.scalar(
            select(AuthSessionRecord).where(
                AuthSessionRecord.token_hash == hash_token(token)
            )
        )
        if auth_session is None or auth_session.revoked_at is not None:
            return None
        expires_at = auth_session.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at <= now:
            return None
        user = session.get(UserRecord, auth_session.user_id)
        if user is None or user.status != "active":
            return None
        return _user_dict(session, user)


def revoke_token(token: str) -> bool:
    """Revoke one token; returns whether an active session was revoked."""
    if not token:
        return False
    with session_scope() as session:
        auth_session = session.scalar(
            select(AuthSessionRecord).where(
                AuthSessionRecord.token_hash == hash_token(token)
            )
        )
        if auth_session is None or auth_session.revoked_at is not None:
            return False
        auth_session.revoked_at = datetime.now(UTC)
        return True


def revoke_user_sessions(user_id: str) -> int:
    """Revoke every active session for a user (global logout)."""
    now = datetime.now(UTC)
    with session_scope() as session:
        sessions = session.scalars(
            select(AuthSessionRecord).where(
                AuthSessionRecord.user_id == user_id,
                AuthSessionRecord.revoked_at.is_(None),
            )
        ).all()
        for auth_session in sessions:
            auth_session.revoked_at = now
        return len(sessions)


def refresh_session(
    token: str, ttl_minutes: int,
) -> tuple[str, dict[str, Any], datetime] | None:
    """Rotate a valid token: revoke the old one and issue a fresh one."""
    user = resolve_token(token)
    if user is None:
        return None
    revoke_token(token)
    new_token_value, expires_at = create_session(user["id"], ttl_minutes)
    return new_token_value, user, expires_at
