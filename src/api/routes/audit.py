"""API route: audit - persistent tool-call ledger (Phase 1.4).

Every run produces an authoritative ``tool_calls`` ledger in the pipeline
state.  When ``AUDIT_STORE_BACKEND=postgres`` the chat routes mirror that
ledger into PostgreSQL; this module exposes the read side and keeps the same
behaviour in memory by default.

Disclosure rule: the routes persist the same redacted projection they already
return to the client (``strip_raw_content``), so raw SQL rows / chunk bodies
are never stored or re-exposed here.

Routes:
- GET /api/audit               - ledger listing (newest first)
- GET /api/audit/{id}          - one record including the redacted input
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel

from src.api.redaction import to_plain
from src.auth.dependencies import CurrentUser, require_permission
from src.auth.scope import DataScope
from src.core.pii_redaction import redact_text, redact_value

logger = logging.getLogger("eae.api.audit")

router = APIRouter(tags=["audit"])

# In-memory audit ledger.  Capped so a long-lived workbench process cannot
# grow without bound; PostgreSQL mode additionally prunes to the same cap.
_audit_logs: dict[str, dict[str, Any]] = {}
_audit_seq = 0
MAX_AUDIT = 1000


class AuditOut(BaseModel):
    id: str
    request_id: str
    question: str
    tool: str
    ok: bool
    error: str | None = None
    evidence_ref: str | None = None
    duration_ms: float | None = None
    audit_id: str | None = None
    created_at: str


class AuditDetail(AuditOut):
    input: dict[str, Any] = {}


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _next_seq() -> int:
    global _audit_seq
    _audit_seq += 1
    return _audit_seq


def _evict_oldest() -> None:
    if len(_audit_logs) > MAX_AUDIT:
        oldest = min(_audit_logs.values(), key=lambda r: r["seq"])
        _audit_logs.pop(oldest["id"], None)


def _summary(record: dict[str, Any]) -> dict[str, Any]:
    """Strip internal fields from a stored record (and mask PII)."""
    return redact_value(
        {
            k: v
            for k, v in record.items()
            if k not in ("input", "seq", "department_id")
        }
    )


def _detail(record: dict[str, Any]) -> dict[str, Any]:
    """Full record for the detail endpoint (drops internal keys, masks PII)."""
    return redact_value(
        {k: v for k, v in record.items() if k not in ("seq", "department_id")}
    )


def _to_out(record: dict[str, Any]) -> AuditOut:
    return AuditOut(**_summary(record))


def _audit_repository():
    """Return the optional PostgreSQL audit repository (Phase 1.4)."""
    from src.db.repositories import get_audit_repository

    return get_audit_repository()


def _mirror_audit(records: list[dict[str, Any]]) -> None:
    """Dual-write audit rows; persistence failures never break the API."""
    if not records:
        return
    repo = _audit_repository()
    if repo is None:
        return
    try:
        repo.add_many(records)
        repo.prune(MAX_AUDIT)
    except Exception:  # noqa: BLE001 - memory store remains authoritative
        logger.warning(
            "tool audit records could not be mirrored to PostgreSQL",
            exc_info=True,
        )


def _build_rows(
    *,
    request_id: str,
    question: str,
    tool_calls: list[Any],
    department_id: str | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    created_at = _now_iso()
    for raw_call in tool_calls or []:
        call = to_plain(raw_call)
        if not isinstance(call, dict):
            continue
        evidence_ref = call.get("evidence_ref")
        audit_id = call.get("audit_id")
        duration = call.get("duration_ms")
        rows.append(
            {
                "id": str(uuid.uuid4()),
                "department_id": department_id,
                "request_id": str(request_id or "")[:128],
                "question": redact_text(str(question or "")),
                "tool": str(call.get("tool", ""))[:64],
                "ok": bool(call.get("ok", False)),
                "error": (
                    redact_text(str(call["error"]))
                    if call.get("error") is not None else None
                ),
                "evidence_ref": (
                    redact_text(str(evidence_ref))[:256]
                    if evidence_ref is not None else None
                ),
                "duration_ms": (
                    float(duration) if duration is not None else None
                ),
                "audit_id": (
                    str(audit_id)[:128] if audit_id is not None else None
                ),
                "input": redact_value(call.get("input") or {}),
                "created_at": created_at,
            }
        )
    return rows


def record_tool_calls(
    *,
    request_id: str,
    question: str,
    tool_calls: list[Any],
    department_id: str | None = None,
) -> int:
    """Record one run's tool-call ledger; returns the number of rows added.

    Callers treat this as best-effort: a persistence failure must never turn a
    successful run into an error response.
    """
    rows = _build_rows(
        request_id=request_id,
        question=question,
        tool_calls=tool_calls,
        department_id=department_id,
    )
    if not rows:
        return 0
    for row in rows:
        row["seq"] = _next_seq()
        _audit_logs[row["id"]] = row
    _evict_oldest()
    _mirror_audit(rows)
    # Phase 5.2: mirror the same redacted ledger into the task trace so tools
    # appear alongside model calls in one trace view.  Best-effort; tracing must
    # never break the audit write or the successful task.
    try:
        from src.trace.runtime import get_trace_service

        get_trace_service().record_tool_calls(
            rows,
            request_id=request_id,
            task=question,
            department_id=department_id,
        )
    except Exception:  # noqa: BLE001 - observational only
        logger.warning("trace tool invocations could not be recorded", exc_info=True)
    return len(rows)


@router.get(
    "/audit",
    response_model=list[AuditOut],
    dependencies=[Depends(require_permission("audit:read"))],
)
def list_audit(
    response: Response,
    limit: int | None = Query(default=None, ge=1, le=MAX_AUDIT),
    offset: int = Query(default=0, ge=0),
    request_id: str | None = Query(default=None),
    tool: str | None = Query(default=None),
    ok: bool | None = Query(default=None),
    user: CurrentUser = None,
) -> list[AuditOut]:
    """Return tool-call audit records, newest first.

    With the PostgreSQL backend enabled, reads prefer the database (so the
    ledger survives a restart) and fall back to memory on failure.

    Authenticated non-admin callers only see their own department
    (Phase 1.8); administrators and anonymous legacy callers see everything.
    """
    scope = DataScope.for_user(user)
    repo = _audit_repository()
    if repo is not None:
        try:
            total = repo.count(
                request_id=request_id, tool=tool, ok=ok,
                department_id=scope.department_id,
                department_scoped=scope.isolated,
            )
            records = repo.list(
                limit=limit,
                offset=offset,
                request_id=request_id,
                tool=tool,
                ok=ok,
                department_id=scope.department_id,
                department_scoped=scope.isolated,
            )
            response.headers["X-Total-Count"] = str(total)
            return [_to_out(record) for record in records]
        except Exception:  # noqa: BLE001 - degrade to memory, never 500
            logger.warning(
                "audit ledger could not be read from PostgreSQL; "
                "falling back to the in-memory store",
                exc_info=True,
            )

    items = sorted(_audit_logs.values(), key=lambda r: r["seq"], reverse=True)
    if request_id:
        items = [r for r in items if r.get("request_id") == request_id]
    if tool:
        items = [r for r in items if r.get("tool") == tool]
    if ok is not None:
        items = [r for r in items if bool(r.get("ok")) is ok]
    items = [r for r in items if scope.allows(r)]
    response.headers["X-Total-Count"] = str(len(items))
    window = items[offset:]
    if limit is not None:
        window = window[:limit]
    return [_to_out(r) for r in window]


@router.get(
    "/audit/{audit_pk}",
    response_model=AuditDetail,
    dependencies=[Depends(require_permission("audit:read"))],
)
def get_audit(audit_pk: str, user: CurrentUser = None) -> AuditDetail:
    """Return one audit record including its redacted tool input."""
    scope = DataScope.for_user(user)
    record: dict[str, Any] | None = None
    repo = _audit_repository()
    if repo is not None:
        try:
            record = repo.get(audit_pk)
        except Exception:  # noqa: BLE001 - degrade to memory, never 500
            logger.warning(
                "audit record %s could not be read from PostgreSQL; "
                "falling back to the in-memory store",
                audit_pk,
                exc_info=True,
            )
    if record is None:
        record = _audit_logs.get(audit_pk)
    if record is None:
        raise HTTPException(
            status_code=404, detail=f"audit record {audit_pk!r} not found",
        )
    if not scope.allows(record):
        raise HTTPException(
            status_code=403, detail="audit record belongs to another department",
        )
    return AuditDetail(**_detail(record))


__all__ = ["router", "record_tool_calls"]
