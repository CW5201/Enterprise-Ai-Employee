"""Development seed for the local auth / RBAC foundation (Phase 1.6).

Run after the migration is applied:

```bash
python -m src.auth.seed
```

System permissions and roles are always (idempotently) created.  A seed
administrator is created only when both ``EAE_ADMIN_USERNAME`` and
``EAE_ADMIN_PASSWORD`` are set.  Passwords are read from the environment and
never printed or committed.

Phase 7.3 adds an optional second identity, ``EAE_APPROVER_USERNAME`` /
``EAE_APPROVER_PASSWORD``.  The four-eyes rule refuses self-approval, so a
one-command demo needs *two* accounts to walk the approval chain: the admin
requests, the approver decides.  The account gets the ``employee`` role
(``tasks:read`` + ``tasks:write``), which is exactly what deciding an approval
requires — and nothing more.
"""

from __future__ import annotations

import os
import sys

from src.auth.service import ensure_user, seed_defaults
from src.core.exceptions import DatabaseError

__all__ = ["main"]


def _pair(prefix: str) -> tuple[str | None, str | None]:
    username = (os.environ.get(f"{prefix}_USERNAME") or "").strip() or None
    password = os.environ.get(f"{prefix}_PASSWORD") or None
    if bool(username) != bool(password):
        print(
            f"{prefix}_USERNAME and {prefix}_PASSWORD must be set together; "
            "skipping that account.",
            file=sys.stderr,
        )
        return None, None
    return username, password


def main() -> int:
    username, password = _pair("EAE_ADMIN")
    approver_username, approver_password = _pair("EAE_APPROVER")
    email = (os.environ.get("EAE_ADMIN_EMAIL") or "").strip() or None
    approver_email = (os.environ.get("EAE_APPROVER_EMAIL") or "").strip() or None

    try:
        summary = seed_defaults(
            admin_username=username,
            admin_password=password,
            admin_email=email,
        )
    except DatabaseError as exc:
        print(f"auth seed failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI reports, never tracebacks secrets
        print(f"auth seed failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(
        "auth seed ok: "
        f"permissions={summary['permissions']} "
        f"roles={summary['roles']} "
        f"admin_created={summary['admin_created']}"
    )
    if not username:
        print(
            "no administrator created (set EAE_ADMIN_USERNAME / "
            "EAE_ADMIN_PASSWORD to create one).",
        )

    if approver_username and approver_password:
        try:
            ensure_user(
                approver_username,
                approver_password,
                roles=["employee"],
                email=approver_email,
                display_name="Demo Approver",
                # Same department as the seed administrator: department
                # isolation still applies, but the approver can see the
                # requests the admin raises (four-eyes demo).
                department_code="default",
            )
        except Exception as exc:  # noqa: BLE001 - CLI reports, never tracebacks secrets
            print(
                f"approver seed failed: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return 1
        print(f"approver ok: username={approver_username} role=employee")

    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
