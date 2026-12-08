"""MinIO-backed report object storage (Phase 1.7).

The report route treats object storage as best-effort: upload failures are
logged and never turn a finished run into an error.  Reads fall back to the
Markdown body persisted in PostgreSQL / memory.
"""

from __future__ import annotations

import io
import logging
from typing import Any, Protocol

from src.core.config_loader import ObjectStorageSettings, get_settings

logger = logging.getLogger("eae.storage")

__all__ = [
    "MinioReportObjectStore",
    "ReportObjectStore",
    "get_report_object_store",
    "report_object_key",
]

_warned: set[str] = set()


def _warn_once(key: str, message: str, *args: object) -> None:
    if key in _warned:
        return
    _warned.add(key)
    logger.warning(message, *args)


def report_object_key(report_id: str) -> str:
    """Deterministic object key for one report body."""
    return f"reports/{report_id}.md"


class ReportObjectStore(Protocol):
    """Object-store contract used by the report routes."""

    def put_report(self, report_id: str, markdown: str) -> str: ...

    def get_report(self, object_key: str) -> str | None: ...

    def remove_report(self, object_key: str) -> None: ...

    def health(self) -> dict[str, Any]: ...


class MinioReportObjectStore:
    """Small wrapper around the official ``minio`` client."""

    def __init__(
        self,
        settings: ObjectStorageSettings,
        *,
        client: Any | None = None,
    ) -> None:
        self.settings = settings
        self._bucket_ready = False
        if client is not None:
            self._client = client
            return
        from minio import Minio

        self._client = Minio(
            settings.endpoint,
            access_key=settings.access_key,
            secret_key=settings.secret_key,
            secure=settings.secure,
        )

    @property
    def bucket(self) -> str:
        return self.settings.bucket

    def _ensure_bucket(self) -> None:
        if self._bucket_ready:
            return
        if not self._client.bucket_exists(self.bucket):
            self._client.make_bucket(self.bucket)
        self._bucket_ready = True

    def ensure_bucket(self) -> None:
        """Create the configured bucket when missing (idempotent)."""
        self._ensure_bucket()

    def put_report(self, report_id: str, markdown: str) -> str:
        """Upload a Markdown body and return its object key."""
        key = report_object_key(report_id)
        payload = markdown.encode("utf-8")
        self._ensure_bucket()
        self._client.put_object(
            self.bucket,
            key,
            io.BytesIO(payload),
            length=len(payload),
            content_type="text/markdown; charset=utf-8",
        )
        return key

    def get_report(self, object_key: str) -> str | None:
        """Return a stored body, or ``None`` when the object is absent."""
        from minio.error import S3Error

        try:
            response = self._client.get_object(self.bucket, object_key)
            try:
                return response.read().decode("utf-8")
            finally:
                response.close()
                response.release_conn()
        except S3Error as exc:
            if exc.code in {"NoSuchKey", "NoSuchBucket", "NoSuchObject"}:
                return None
            raise

    def remove_report(self, object_key: str) -> None:
        """Delete one object (used by tests / future retention jobs)."""
        self._client.remove_object(self.bucket, object_key)

    def health(self) -> dict[str, Any]:
        """Report reachability without raising."""
        try:
            exists = bool(self._client.bucket_exists(self.bucket))
            return {
                "ok": True,
                "configured": True,
                "bucket": self.bucket,
                "bucket_exists": exists,
            }
        except Exception as exc:  # noqa: BLE001 - health reports, never raises
            return {
                "ok": False,
                "configured": True,
                "bucket": self.bucket,
                "error": f"{type(exc).__name__}: {exc}"[:300],
            }


def get_report_object_store() -> ReportObjectStore | None:
    """Return the configured object store, or ``None`` when disabled."""
    settings = get_settings().object_storage
    if not settings.enabled:
        return None
    if not settings.configured:
        _warn_once(
            "unconfigured:object_storage",
            "MINIO_ENABLED=true but endpoint / access key / secret key are "
            "incomplete; report object storage is disabled",
        )
        return None
    try:
        return MinioReportObjectStore(settings)
    except Exception:  # noqa: BLE001 - missing SDK / bad config must not crash
        _warn_once(
            "init:object_storage",
            "could not initialise MinIO report object storage",
        )
        logger.warning("MinIO initialisation failed", exc_info=True)
        return None
