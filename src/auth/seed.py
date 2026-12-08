"""Development seed for the local auth / RBAC foundation (Phase 1.6).

Run after the migration is applied:

```bash
python -m src.auth.seed
```

System permissions and roles are always (idempotently) created.  A seed
administrator is created only when both ``EAE_ADMIN_USERNAME`` and
``EAE_ADMIN_PASSWORD`` are set.  Passwords are read from the environment and
never printed or committed.
"""

from __future__ import annotations

import os
import sys

from src.auth.service import seed_defaults
from src.core.exceptions import DatabaseError

__all__ = ["main"]


def main() -> int:
    username = (os.environ.get("EAE_ADMIN_USERNAME") or "").strip() or None
    password = os.environ.get("EAE_ADMIN_PASSWORD") or None
    email = (os.environ.get("EAE_ADMIN_EMAIL") or "").strip() or None

    if bool(username) != bool(password):
        print(
            "EAE_ADMIN_USERNAME and EAE_ADMIN_PASSWORD must be set together; "
            "skipping administrator creation.",
            file=sys.stderr,
        )
        username = password = None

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
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
