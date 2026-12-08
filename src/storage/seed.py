"""Create the configured report object bucket (Phase 1.7).

Run after starting the Compose ``minio`` service:

```bash
python -m src.storage.seed
```

Idempotent; credentials are read from the environment and never printed.
"""

from __future__ import annotations

import sys

from src.core.config_loader import get_settings
from src.storage.object_store import MinioReportObjectStore

__all__ = ["main"]


def main() -> int:
    settings = get_settings().object_storage
    if not settings.configured:
        print(
            "object storage is not configured: set MINIO_ENABLED=true and "
            "MINIO_ACCESS_KEY / MINIO_SECRET_KEY",
            file=sys.stderr,
        )
        return 1
    try:
        store = MinioReportObjectStore(settings)
        store.ensure_bucket()
    except Exception as exc:  # noqa: BLE001 - CLI reports, never tracebacks secrets
        print(
            f"object storage seed failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1

    print(f"object storage seed ok: bucket={settings.bucket}")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
