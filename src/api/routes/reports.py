"""API route: reports - report assembly, listing, retrieval and download.

Phase 6.7: every finished run (``POST /api/chat`` and ``POST /api/chat/stream``)
assembles a Markdown report through :class:`src.tools.report_tool.ReportTool`
and stores it in an in-memory store, mirroring the task store in
``routes/tasks.py`` (no new DB dependency).  Nothing is synthesised here: a
report exists because a run produced it, otherwise the list is empty.

Disclosure rule: a stored report never exposes more than the API response of
the run that produced it did - the chat route stores the same evidence it
returned, the streaming route stores the same sanitised evidence it streamed.

Routes:
- GET /api/reports                - report listing (newest first)
- GET /api/reports/{id}           - one report, incl. the Markdown body
- GET /api/reports/{id}/download  - the same body as a ``.md`` attachment
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from src.auth.dependencies import CurrentUser, require_permission
from src.auth.scope import DataScope
from src.core.pii_redaction import redact_text, redact_value

logger = logging.getLogger("eae.api.reports")

router = APIRouter(tags=["reports"])

# In-memory report store.  Capped so a long-lived workbench process cannot
# grow without bound: the oldest report is evicted first.
_reports: dict[str, dict[str, Any]] = {}
_reports_seq = 0
MAX_REPORTS = 200

_TITLE_MAX = 40


class ReportOut(BaseModel):
    """Report summary (no Markdown body) for the listing table."""

    id: str
    title: str
    question: str
    request_id: str
    created_at: str
    format: str = "markdown"
    content_chars: int = 0
    evidence_count: int = 0
    supported_claims: int = 0
    unsupported_claims: int = 0
    conflicts: int = 0


class ReportDetail(ReportOut):
    """Report with its assembled Markdown body."""

    markdown: str = ""


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _title(question: str) -> str:
    """A short, human-readable subject for the listing table."""
    text = " ".join(question.split())
    return text if len(text) <= _TITLE_MAX else text[: _TITLE_MAX - 1] + "…"


def _summary(record: dict[str, Any]) -> dict[str, Any]:
    """Strip the Markdown body and internal keys from a stored record."""
    return redact_value(
        {
            k: v
            for k, v in record.items()
            if k not in ("markdown", "seq", "object_key", "department_id")
        }
    )


def _object_store():
    """Return the optional MinIO report object store (Phase 1.7)."""
    from src.storage import get_report_object_store

    return get_report_object_store()


def _upload_report_object(record: dict[str, Any]) -> None:
    """Best-effort upload of the Markdown body; DB / memory always keeps a copy."""
    store = _object_store()
    if store is None:
        return
    try:
        record["object_key"] = store.put_report(
            str(record["id"]), str(record.get("markdown", "")),
        )
    except Exception:  # noqa: BLE001 - object storage is optional
        logger.warning(
            "report %s could not be uploaded to object storage",
            record.get("id"),
            exc_info=True,
        )


def _markdown(record: dict[str, Any]) -> str:
    """Prefer the object store, falling back to the persisted Markdown body.

    Phase 6.3: the body is masked on the way out as well, so an older stored
    report (written before the policy, or read from object storage) cannot
    leak PII through the detail / download routes.
    """
    fallback = redact_text(str(record.get("markdown") or ""))
    store = _object_store()
    if store is None:
        return fallback
    from src.storage import report_object_key

    key = record.get("object_key") or report_object_key(str(record["id"]))
    try:
        stored = store.get_report(str(key))
    except Exception:  # noqa: BLE001 - degrade to the database copy
        logger.warning(
            "report %s could not be read from object storage",
            record.get("id"),
            exc_info=True,
        )
        return fallback
    if stored is None:
        return fallback
    record["markdown"] = redact_text(stored)
    return record["markdown"]


def _report_repository():
    """Return the optional PostgreSQL report repository (Phase 1.2)."""
    from src.db.repositories import get_report_repository

    return get_report_repository()


def _mirror_report(record: dict[str, Any]) -> None:
    """Dual-write one report; persistence failures never break the API."""
    repo = _report_repository()
    if repo is None:
        return
    try:
        repo.upsert(record)
        repo.prune(MAX_REPORTS)
    except Exception:  # noqa: BLE001 - memory store remains authoritative
        logger.warning(
            "report %s could not be mirrored to PostgreSQL",
            record.get("id"),
            exc_info=True,
        )


# Terminal statuses that mean "this run produced an answer worth exporting".
#
# The Phase 4 tail overwrites ``status`` as it runs (answer_generation ->
# claim_extraction -> answer_guard), so the terminal value is a claim / guard
# status, never the answer node's plain "completed".  Gating on
# ``status == "completed"`` therefore disabled the report feature for every
# real run in the app's configuration (phase4=True) — see FH-SSE-004.
_REPORTABLE_STATUSES: frozenset[str] = frozenset({
    "completed",              # answer_generation
    "completed_fallback",     # answer_generation, LLM unavailable
    # An honest "I have no evidence for this" is still a finished run with an
    # answer.  Leaving it out made the task history mark it ``failed`` (red)
    # while the result panel rendered the same run as success, and skipped
    # the report entirely.
    "completed_no_evidence",  # answer_generation, nothing to cite
    "executed",               # multi-tool orchestrator (no phase-4 tail)
    "claims_extracted",       # claim_extraction
    "claims_empty",           # claim_extraction: no claims to verify
    "verified",               # answer_guard: every claim supported
    "guarded",                # answer_guard: unsupported / conflicting claims
    "guard_blocked",          # answer_guard: critical claim unsupported
})


def should_record_report(*, status: str, answer: str) -> bool:
    """Whether a finished run should become a report.

    Runs that produced an answer are exported, including ones the guard
    annotated or blocked (the report carries the claim verdicts, which is
    exactly what a reader needs to judge the answer).  Clarification replies
    and failed runs are not: no task was executed, so there is nothing to
    export.
    """
    return bool(answer.strip()) and status in _REPORTABLE_STATUSES


def record_run_report(
    *,
    request_id: str,
    question: str,
    answer: str,
    evidence: list[dict[str, Any]] | None = None,
    verification_summary: dict[str, Any] | None = None,
    charts: list[dict[str, Any]] | None = None,
    department_id: str | None = None,
) -> ReportOut:
    """Assemble a report from one finished run and store it.

    Assembly failures are logged and stored as an empty body rather than
    raised: a broken report must never turn a successful task into a failed
    HTTP response.
    """
    global _reports_seq

    from src.tools.report_tool import ReportTool

    # Phase 6.3: mask PII before assembly so the stored record, the object
    # store copy, the listing and the download all share one policy.
    question = redact_text(question)
    answer = redact_text(answer)
    items = redact_value(list(evidence or []))
    summary = verification_summary or {}
    result = ReportTool().run(
        answer=answer,
        evidence=items,
        charts=charts,
        question=question,
        verification_summary=summary,
    )
    if not result.get("ok"):
        logger.warning("report assembly failed for request %s: %s", request_id, result.get("error"))

    markdown = (result.get("data") or {}).get("report_markdown") or ""
    _reports_seq += 1
    report_id = str(uuid.uuid4())
    record: dict[str, Any] = {
        "id": report_id,
        "seq": _reports_seq,
        "department_id": department_id,
        "title": _title(question),
        "question": question,
        "request_id": request_id,
        "created_at": _now_iso(),
        "format": "markdown",
        "markdown": markdown,
        "object_key": None,
        "content_chars": len(markdown),
        "evidence_count": len(items),
        "supported_claims": int(summary.get("supported_claims") or 0),
        "unsupported_claims": int(summary.get("unsupported_claims") or 0),
        "conflicts": int(summary.get("conflicts") or 0),
    }
    _reports[report_id] = record

    if len(_reports) > MAX_REPORTS:
        oldest = min(_reports.values(), key=lambda r: r["seq"])
        _reports.pop(oldest["id"], None)

    _upload_report_object(record)
    _mirror_report(record)
    return ReportOut(**_summary(record))


def _get(report_id: str) -> dict[str, Any]:
    repo = _report_repository()
    if repo is not None:
        try:
            record = repo.get(report_id)
            if record is not None:
                return record
        except Exception:  # noqa: BLE001 - degrade to memory, never 500
            logger.warning(
                "report %s could not be read from PostgreSQL; "
                "falling back to the in-memory store",
                report_id,
                exc_info=True,
            )
    record = _reports.get(report_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"report {report_id!r} not found")
    return record


@router.get(
    "/reports",
    response_model=list[ReportOut],
    dependencies=[Depends(require_permission("reports:read"))],
)
def list_reports(
    response: Response,
    limit: int | None = Query(default=None, ge=1, le=MAX_REPORTS),
    offset: int = Query(default=0, ge=0),
    request_id: str | None = Query(default=None),
    user: CurrentUser = None,
) -> list[ReportOut]:
    """Return generated reports, newest first.

    Optional ``limit`` / ``offset`` / ``request_id`` narrow the result without
    changing the default response: with no parameters this is still the full,
    newest-first list.  ``X-Total-Count`` reports the number of rows matching
    the filters (before pagination).

    With the PostgreSQL backend enabled, reads prefer the database (so the
    report list survives a restart) and fall back to memory on failure.

    Authenticated non-admin callers only see their own department
    (Phase 1.8); anonymous legacy callers and administrators see everything.
    """
    scope = DataScope.for_user(user)
    repo = _report_repository()
    if repo is not None:
        try:
            total = repo.count(
                request_id=request_id,
                department_id=scope.department_id,
                department_scoped=scope.isolated,
            )
            records = repo.list(
                limit=limit, offset=offset, request_id=request_id,
                department_id=scope.department_id,
                department_scoped=scope.isolated,
            )
            response.headers["X-Total-Count"] = str(total)
            return [ReportOut(**_summary(r)) for r in records]
        except Exception:  # noqa: BLE001 - degrade to memory, never 500
            logger.warning(
                "report list could not be read from PostgreSQL; "
                "falling back to the in-memory store",
                exc_info=True,
            )

    ordered = sorted(_reports.values(), key=lambda r: r["seq"], reverse=True)
    if request_id:
        ordered = [r for r in ordered if r.get("request_id") == request_id]
    ordered = [r for r in ordered if scope.allows(r)]
    response.headers["X-Total-Count"] = str(len(ordered))
    window = ordered[offset:]
    if limit is not None:
        window = window[:limit]
    return [ReportOut(**_summary(r)) for r in window]


def _authorize(record: dict[str, Any], user: CurrentUser) -> None:
    if not DataScope.for_user(user).allows(record):
        raise HTTPException(
            status_code=403, detail="report belongs to another department",
        )


@router.get(
    "/reports/{report_id}",
    response_model=ReportDetail,
    dependencies=[Depends(require_permission("reports:read"))],
)
def get_report(report_id: str, user: CurrentUser = None) -> ReportDetail:
    """Return one report including its assembled Markdown body."""
    record = _get(report_id)
    _authorize(record, user)
    return ReportDetail(**_summary(record), markdown=_markdown(record))


@router.get(
    "/reports/{report_id}/download",
    dependencies=[Depends(require_permission("reports:read"))],
)
def download_report(
    report_id: str, user: CurrentUser = None,
) -> PlainTextResponse:
    """Return the report as a downloadable Markdown file."""
    record = _get(report_id)
    _authorize(record, user)
    return PlainTextResponse(
        _markdown(record),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="report-{report_id[:8]}.md"',
        },
    )


__all__ = [
    "MAX_REPORTS",
    "ReportDetail",
    "ReportOut",
    "record_run_report",
    "router",
    "should_record_report",
]
