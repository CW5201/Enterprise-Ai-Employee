"""Route: POST /api/chat — run one enterprise task end to end.

The handler delegates to the LangGraph pipeline (:class:`DigitalEmployee`),
serialises the final AgentState into the response contract and records
stage latencies for observability.  A successful run is additionally
assembled into a downloadable report (Phase 6.7, see routes/reports.py);
SSE streaming lives in routes/chat_stream.py.

The Pydantic request/response models live here (not in ``main.py``) to
avoid the circular import between the app factory and its routes.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from src.api.redaction import (
    redact_outgoing,
    sanitize_evidence_list,
    strip_raw_content,
    to_plain,
)
from src.api.routes.audit import record_tool_calls
from src.api.routes.reports import record_run_report, should_record_report
from src.api.routes.tasks import record_task, task_status_for_run
from src.auth.dependencies import CurrentUser, require_permission
from src.auth.scope import department_for_write
from src.core.state import AgentState
from src.graph.builder import DigitalEmployee

logger = logging.getLogger("eae.api.chat")


class ChatRequest(BaseModel):
    """POST /api/chat request body."""

    message: str
    request_id: str | None = None


class ChatResponse(BaseModel):
    """POST /api/chat response body."""

    request_id: str
    answer: str
    intent: str
    route: str
    sql: str
    evidence: list[dict[str, Any]]
    tool_calls: list[dict[str, Any]]
    status: str
    latency: dict[str, float]
    # Phase 4 Claim-Evidence Verification
    sources: list[dict[str, Any]] = []
    verification: list[dict[str, Any]] = []
    verification_summary: dict[str, Any] = {}
    guard: dict[str, Any] = {}


router = APIRouter(tags=["chat"])


def _employee(request: Request) -> DigitalEmployee:
    return request.app.state.employee


@router.post(
    "/chat",
    response_model=ChatResponse,
    dependencies=[Depends(require_permission("tasks:write"))],
)
def chat(
    request: Request, body: ChatRequest, user: CurrentUser = None,
) -> dict[str, Any]:
    """Run one natural-language enterprise task through the full pipeline."""
    text = body.message.strip()
    if not text:
        raise HTTPException(status_code=400, detail="`message` must be a non-empty string")

    department_id = department_for_write(user)
    # Phase 5.2: the run generates its own request id, but the department must
    # be visible to the trace records written while the graph runs.  Binding the
    # department (and query) here lets ``DigitalEmployee.run`` fill in the
    # request id without every test double needing a new keyword argument.
    from src.trace.context import set_trace_context

    set_trace_context(task=text, department_id=department_id)
    try:
        final: AgentState = _employee(request).run(
            text, request_id=body.request_id,
        )
    except Exception as exc:  # noqa: BLE001 - surface a structured error, never a 500 stack
        logger.exception("pipeline failed for request %s", body.request_id)
        # Keep the raw exception in the server log; the client gets a short,
        # generic message so internal detail (SQL fragments, endpoint URLs,
        # collection names, claim text) never reaches the browser.
        raise HTTPException(status_code=502, detail="任务执行失败，请稍后重试或联系管理员") from exc

    # Project evidence/tool output through the same whitelist the SSE route
    # uses (src/api/redaction.py).  Raw SQL rows and full RAG chunk text must
    # not leak just because the caller chose the blocking endpoint; the
    # fields the workbench reads (columns, row_count, content preview,
    # source_ref, score) are preserved.
    evidence = sanitize_evidence_list(final.get("evidence"))
    tool_calls = strip_raw_content(to_plain(final.get("tool_calls") or []))

    payload: dict[str, Any] = {
        "request_id": final.get("request_id", ""),
        "answer": final.get("answer", ""),
        "intent": final.get("intent", ""),
        "route": final.get("route", ""),
        "sql": final.get("sql", ""),
        "evidence": evidence,
        "tool_calls": tool_calls,
        "status": final.get("status", ""),
        "latency": final.get("latency", {}),
        # Phase 4: user-safe citations + verification verdicts.  The guard
        # has already stripped internal credentials / stack traces; only
        # doc titles, chunk refs, table names and KG templates are exposed.
        # A final recursive strip guards against future nodes attaching raw
        # payloads to these structures.
        "sources": strip_raw_content(to_plain(final.get("answer_sources") or [])),
        "verification": strip_raw_content(to_plain(final.get("verification_results") or [])),
        "verification_summary": strip_raw_content(to_plain(final.get("verification_summary") or {})),
        "guard": strip_raw_content(to_plain(final.get("guard_decision") or {})),
    }

    # Phase 6.3: one unified PII policy for every outgoing field (answer, SQL,
    # citation text, verification reasons).  Applying it before the report /
    # task / audit writers means the persisted copies inherit the same mask.
    payload = redact_outgoing(payload)

    # Phase 6.7: the same run is also assembled into a downloadable report.
    # Only runs that produced an answer are recorded - a clarification reply
    # or a failed run has nothing to export, and the caller already sees the
    # outcome in the response.  A report failure is logged, never allowed to
    # fail a successful task.
    if should_record_report(status=payload["status"], answer=payload["answer"]):
        try:
            record_run_report(
                request_id=payload["request_id"],
                question=text,
                answer=payload["answer"],
                evidence=payload["evidence"],
                verification_summary=payload["verification_summary"],
                department_id=department_id,
            )
        except Exception:  # noqa: BLE001
            logger.exception("report assembly failed for request %s", payload["request_id"])

    # 任务历史 (FH-TASK-001 for the blocking path).  The streaming route
    # already recorded every run, so a workbench user running the same task
    # through POST /api/chat saw its report in the report centre while 任务
    # history stayed empty.  When the caller is POST /api/tasks, that route
    # has pre-created a "running" record under the same request_id and this
    # write updates it in place (same id) rather than adding a second row.
    # Recording is best-effort: it must never fail an already successful run.
    try:
        record_task(
            question=text,
            status=task_status_for_run(status=str(payload["status"]), answer=str(payload["answer"])),
            route=str(payload["route"] or ""),
            answer=str(payload["answer"] or ""),
            latency_ms=float((payload.get("latency") or {}).get("total_ms") or 0.0),
            task_id=str(payload["request_id"] or "") or None,
            department_id=department_id,
        )
    except Exception:  # noqa: BLE001
        logger.exception("failed to record run in task history (request %s)", payload["request_id"])

    # Phase 1.4: persist the same redacted tool-call ledger the response
    # exposes.  Best-effort, like report/task recording.
    try:
        record_tool_calls(
            request_id=str(payload["request_id"] or ""),
            question=text,
            tool_calls=tool_calls,
            department_id=department_id,
        )
    except Exception:  # noqa: BLE001
        logger.exception("failed to record tool audit (request %s)", payload["request_id"])

    return payload


__all__ = ["router", "ChatRequest", "ChatResponse"]
