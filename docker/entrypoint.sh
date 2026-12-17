#!/bin/sh
# ---------------------------------------------------------------------------
# Enterprise AI Employee - API container entrypoint (Phase 7.1)
#
# Order matters: wait for PostgreSQL -> migrate -> seed RBAC / bucket -> exec.
# Every step is idempotent and every step is skippable, so the same image runs
# in the one-command demo, in CI, and behind a real deployment.
#
#   POSTGRES_ENABLED   step 1-2 only run when "true"
#   SKIP_DB_INIT=1     skip migrations / seeding entirely (pure memory mode)
#   EAE_ADMIN_*        when set, the seed creates the demo administrator
#   MINIO_ENABLED      when "true", ensures the report bucket exists
# ---------------------------------------------------------------------------
set -eu

log() { echo "[eae-entrypoint] $*"; }

wait_for_postgres() {
    python - <<'PY'
import os
import sys
import time

import psycopg

host = os.environ.get("POSTGRES_HOST", "postgres")
port = int(os.environ.get("POSTGRES_PORT", "5432"))
dbname = os.environ.get("POSTGRES_DB", "eae")
user = os.environ.get("POSTGRES_USER", "eae")
password = os.environ.get("POSTGRES_PASSWORD", "")
timeout = int(os.environ.get("POSTGRES_WAIT_SECONDS", "60"))

deadline = time.monotonic() + timeout
while True:
    try:
        with psycopg.connect(
            host=host, port=port, dbname=dbname, user=user,
            password=password, connect_timeout=5,
        ):
            print(f"[eae-entrypoint] postgres ready at {host}:{port}/{dbname}")
            sys.exit(0)
    except Exception as exc:  # noqa: BLE001 - retry loop, never print the password
        if time.monotonic() >= deadline:
            print(
                f"[eae-entrypoint] postgres not ready after {timeout}s "
                f"({type(exc).__name__}); giving up",
                file=sys.stderr,
            )
            sys.exit(1)
        time.sleep(2)
PY
}

if [ "${POSTGRES_ENABLED:-false}" = "true" ] && [ "${SKIP_DB_INIT:-0}" != "1" ]; then
    wait_for_postgres

    log "applying Alembic migrations"
    python -m alembic upgrade head

    log "seeding RBAC defaults"
    python -m src.auth.seed
fi

if [ "${MINIO_ENABLED:-false}" = "true" ] && [ "${SKIP_DB_INIT:-0}" != "1" ]; then
    # Best effort: object storage is optional, so a MinIO hiccup must not stop
    # the API from serving (reports simply stay in the database / memory).
    log "ensuring the report bucket exists"
    python -m src.storage.seed || log "object storage seed failed (continuing)"
fi

exec "$@"
