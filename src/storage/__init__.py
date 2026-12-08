"""Report object storage (Phase 1.7).

Wraps MinIO's S3-compatible API behind a tiny protocol so the report route can
upload Markdown bodies and download them without leaking storage details into
the rest of the application.  Disabled by default; PostgreSQL still stores the
Markdown body as the fallback.
"""

from __future__ import annotations

from src.storage.object_store import (
    MinioReportObjectStore,
    ReportObjectStore,
    get_report_object_store,
    report_object_key,
)

__all__ = [
    "MinioReportObjectStore",
    "ReportObjectStore",
    "get_report_object_store",
    "report_object_key",
]
