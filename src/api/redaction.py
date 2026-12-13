"""Shared response redaction for the chat endpoints.

Both ``POST /api/chat`` (one-shot JSON) and ``POST /api/chat/stream`` (SSE)
return evidence records that originate in the pipeline state.  Those records
carry the raw tool output — SQL ``rows`` and full RAG chunk text — which must
never reach the browser.  Keeping the projection in one module guarantees that
the two transports apply exactly the same disclosure policy (ADR-013 /
ADR-014): identifiers, source refs, column names, counts and a bounded chunk
preview are exposed; raw business rows and full documents stay server-side.
"""

from __future__ import annotations

from typing import Any

from src.core.pii_redaction import redact_text, redact_value

# Keys that carry raw business rows or document text.  They are dropped from
# everything sent to the client: identifiers, counts and scores are enough for
# the trace / evidence panel, and the disclosure rule for the chat endpoints is
# "user-safe projection only" (see ADR-013).
RAW_CONTENT_KEYS: frozenset[str] = frozenset({
    "content", "payload", "rows", "results", "evidence", "error_details",
})

# How much of a RAG chunk the evidence panel is allowed to show.  The panel
# slices 120 chars for its list row; this is the richer preview for the detail
# view, still far short of a full document.
EVIDENCE_PREVIEW_CHARS = 280


def to_plain(value: Any) -> Any:
    """Normalise a state value for the wire: models -> dicts, lists -> lists.

    Nodes write Pydantic models into the state channels (``EvidenceItem``,
    ``ToolCallRecord``, ``SQLResultPayload`` …).  ``stream_mode="updates"``
    hands them back untouched, so converting here is what keeps the browser
    payload structured instead of a stringified repr.
    """
    if isinstance(value, list):
        return [to_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: to_plain(v) for k, v in value.items()}
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump()
    return value


def strip_raw_content(value: Any) -> Any:
    """Recursively drop raw rows / chunk text from a value headed for the wire.

    Applied to ``sql_result`` (drops ``rows``), ``tool_results`` (drops the
    per-tool ``data.rows`` / full RAG ``results``) and the Phase 4
    ``evidence_v4`` records (drops ``content``).  Remaining strings are passed
    through the unified PII policy (Phase 6.3).
    """
    if isinstance(value, list):
        return [strip_raw_content(v) for v in value]
    if isinstance(value, dict):
        return {
            k: strip_raw_content(v)
            for k, v in value.items()
            if k not in RAW_CONTENT_KEYS
        }
    if isinstance(value, str):
        return redact_text(value)
    return value


def redact_outgoing(value: Any) -> Any:
    """Apply the unified PII policy to a response value.

    Callers project raw rows / chunk text first (``strip_raw_content`` /
    ``sanitize_evidence``); this step masks the PII that remains in scalar
    fields and nested dictionaries.
    """
    return redact_value(value)


def sanitize_evidence(ev: Any) -> dict[str, Any]:
    """Strip raw row data / chunk text from an evidence record.

    The guard node only sanitises ``answer_sources``; the raw ``evidence``
    records in state still carry full row data and chunk text (PII).  Both chat
    endpoints expose only user-safe fields.

    The frontend evidence panel reads ``ev.payload.columns`` and ``ev.content``,
    so dropping both outright made the streamed evidence details permanently
    blank.  Replace them with a *safe* projection instead: column names and row
    counts for SQL (never the rows), and a short preview for RAG.
    """
    data = to_plain(ev)
    if not isinstance(data, dict):
        return redact_value({"source_type": "unknown", "source_ref": str(data)})
    out = {k: v for k, v in data.items() if k not in ("payload", "content")}

    source_type = str(out.get("source_type") or "")
    raw_payload = data.get("payload")
    raw_payload = raw_payload if isinstance(raw_payload, dict) else {}

    safe_payload: dict[str, Any] = {}
    if source_type in ("duckdb", "sql"):
        # Column names and counts are metadata; ``rows`` is the raw business
        # data that must never cross the chat endpoints.
        cols = raw_payload.get("columns") or data.get("columns")
        if cols:
            safe_payload["columns"] = [str(c) for c in cols]
        if raw_payload.get("sql"):
            safe_payload["sql"] = raw_payload["sql"]
        if raw_payload.get("truncated") is not None:
            safe_payload["truncated"] = raw_payload["truncated"]
    elif source_type in ("milvus", "rag", "fake"):
        chunk = data.get("content") or raw_payload.get("content") or ""
        if chunk:
            # The panel renders a 120-char preview; send a little more so the
            # tooltip is useful but the full document stays server-side.
            safe_payload["preview"] = str(chunk)[:EVIDENCE_PREVIEW_CHARS]
    else:
        # kg / analysis and anything unknown: keep only scalars.
        safe_payload = {
            k: v for k, v in raw_payload.items()
            if isinstance(v, (str, int, float, bool, type(None)))
        }

    out["payload"] = safe_payload
    out["row_count"] = (
        data.get("row_count")
        if data.get("row_count") is not None
        else raw_payload.get("row_count")
    )
    if source_type in ("milvus", "rag", "fake") and "preview" in safe_payload:
        # evDetail() falls back to ev.content when payload is empty.
        out["content"] = safe_payload["preview"]
    # Phase 6.3: mask any PII in the preview / refs that survive projection.
    return redact_value(out)


def sanitize_evidence_list(items: Any) -> list[dict[str, Any]]:
    """Project every evidence record in ``items`` through :func:`sanitize_evidence`."""
    return [sanitize_evidence(ev) for ev in (items or [])]


__all__ = [
    "EVIDENCE_PREVIEW_CHARS",
    "RAW_CONTENT_KEYS",
    "redact_outgoing",
    "sanitize_evidence",
    "sanitize_evidence_list",
    "strip_raw_content",
    "to_plain",
]
