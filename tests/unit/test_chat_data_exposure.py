"""Data-exposure contract for both chat endpoints (Phase 0).

The pipeline's ``EvidenceItem`` records carry the raw tool output: SQL ``rows``
and the full text of RAG chunks.  Only the SSE route used to project those
through a whitelist, so ``POST /api/chat`` returned the raw business data in
its JSON body.  These tests pin the shared policy:

- no SQL row values on either transport;
- RAG text is truncated to a bounded preview;
- the fields the workbench actually reads (columns, row_count, source_ref,
  score, content preview) are still present;
- the two endpoints return the same projected evidence for the same run.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

os.environ["EAE_RAG_BACKEND"] = "fake"
os.environ["EMBEDDING_FORCE_OFFLINE"] = "1"
os.environ["LLM_FORCE_OFFLINE"] = "1"

_SQL_SECRET = "ROW-SECRET-12345"
_RAG_SECRET = "FULL-DOCUMENT-SECRET-" + ("x" * 600)

_SQL_EVIDENCE = {
    "evidence_id": "ev-test-sql",
    "source_type": "duckdb",
    "source_ref": "duckdb:SELECT COUNT(*) FROM fact_sale",
    "content": "共 1 行",
    "payload": {
        "sql": "SELECT COUNT(*) FROM fact_sale",
        "columns": ["count"],
        "rows": [[_SQL_SECRET]],
        "row_count": 1,
    },
    "score": None,
    "metadata": {"intent": "data_query"},
}
_RAG_EVIDENCE = {
    "evidence_id": "ev-test-rag",
    "source_type": "milvus",
    "source_ref": "milvus:chunk-1",
    "content": _RAG_SECRET,
    "payload": {
        "chunk_id": "chunk-1",
        "text": _RAG_SECRET,
        "source": "hr/handbook",
        "metadata": {"title": "员工手册"},
        "score": 0.91,
    },
    "score": 0.91,
    "metadata": {"title": "员工手册", "source": "hr/handbook"},
}

_FINAL_STATE: dict[str, Any] = {
    "request_id": "req-exposure-1",
    "answer": "共 1 行",
    "intent": "data_query",
    "route": "multi_tool",
    "sql": "SELECT COUNT(*) FROM fact_sale",
    "evidence": [_SQL_EVIDENCE, _RAG_EVIDENCE],
    "tool_calls": [
        {
            "tool": "sql_tool",
            "ok": True,
            "input": {"sql": "SELECT COUNT(*) FROM fact_sale", "rows": [[_SQL_SECRET]]},
            "error": None,
            "evidence_ref": "duckdb:SELECT COUNT(*) FROM fact_sale",
            "duration_ms": 12.0,
            "audit_id": "audit-1",
        }
    ],
    "status": "completed",
    "latency": {"total_ms": 20.0},
    "answer_sources": [
        {"evidence_id": "ev-test-sql", "source_type": "duckdb", "source": "fact_sale", "score": None}
    ],
    "verification_results": [
        {"claim_id": "c1", "evidence_ids": ["ev-test-sql"], "status": "supported", "supported": True}
    ],
    "verification_summary": {"total": 1, "supported": 1},
    "guard_decision": {"block": False, "reason": "ok"},
}


class _FakeGraph:
    def stream(self, state: dict[str, Any], stream_mode: str = "updates") -> Iterator[dict[str, Any]]:
        assert stream_mode == "updates"
        # One answer-node delta carrying the same records the real pipeline
        # writes.  The route folds append channels itself (LangGraph semantics).
        yield {"answer": _FINAL_STATE}


class _FakeEmployee:
    def __init__(self) -> None:
        self._graph = _FakeGraph()

    def run(self, text: str, *, request_id: str | None = None) -> dict[str, Any]:
        return dict(_FINAL_STATE, user_query=text, request_id=request_id or _FINAL_STATE["request_id"])


@pytest.fixture()
def client() -> TestClient:
    from src.api.main import create_app

    app = create_app()
    app.state.employee = _FakeEmployee()
    return TestClient(app, raise_server_exceptions=False)


def _sse_events(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        for line in block.split("\n"):
            if line.startswith("data:"):
                out.append(json.loads(line[5:].strip()))
    return out


def _evidence_by_id(items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {str(ev["evidence_id"]): ev for ev in items}


@pytest.mark.unit
def test_chat_response_redacts_rows_and_full_chunk_text(client: TestClient) -> None:
    r = client.post("/api/chat", json={"message": "统计订单总数"})
    assert r.status_code == 200
    body = r.json()

    raw = json.dumps(body, ensure_ascii=False)
    assert _SQL_SECRET not in raw, "POST /api/chat leaked a raw SQL row value"
    assert _RAG_SECRET not in raw, "POST /api/chat leaked the full RAG chunk text"

    evidence = _evidence_by_id(body["evidence"])
    sql_ev = evidence["ev-test-sql"]
    # Workbench-facing metadata survives; raw rows do not.
    assert sql_ev["payload"]["columns"] == ["count"]
    assert sql_ev["payload"]["sql"] == "SELECT COUNT(*) FROM fact_sale"
    assert "rows" not in sql_ev["payload"]
    assert sql_ev["row_count"] == 1

    rag_ev = evidence["ev-test-rag"]
    assert rag_ev["payload"]["preview"] == _RAG_SECRET[:280]
    assert rag_ev["content"] == rag_ev["payload"]["preview"]
    assert len(rag_ev["content"]) <= 280
    assert rag_ev["source_ref"] == "milvus:chunk-1"

    # Tool-call inputs are projected too (no nested "rows").
    assert "rows" not in json.dumps(body["tool_calls"])
    assert body["sources"] and body["verification"] and body["guard"] is not None


@pytest.mark.unit
def test_chat_and_stream_return_the_same_evidence_projection(client: TestClient) -> None:
    chat_body = client.post("/api/chat", json={"message": "统计订单总数"}).json()
    events = _sse_events(client.post("/api/chat/stream", json={"message": "统计订单总数"}).text)
    completed = next(e for e in events if e["type"] == "completed")["payload"]

    assert completed["evidence"] == chat_body["evidence"], (
        "the one-shot and streaming endpoints must apply the same evidence whitelist"
    )


@pytest.mark.unit
def test_stream_still_emits_legacy_step_names(client: TestClient) -> None:
    events = _sse_events(client.post("/api/chat/stream", json={"message": "统计订单总数"}).text)
    steps = {e["step"] for e in events}
    assert "answer" in steps, f"SSE step contract changed: {sorted(steps)}"
    assert "answer_generation" not in steps, "internal LangGraph node name leaked into SSE"
