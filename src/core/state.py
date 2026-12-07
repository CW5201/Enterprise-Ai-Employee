"""AgentState — the single shared state of the LangGraph task pipeline.

Design rules (docs/ARCHITECTURE.md):
- Every node reads/writes ONLY this state; no global variables carry task
  state between nodes.
- All fields have explicit types; optional fields default to empty and are
  always nullable-safe.
- List channels use an append reducer: a node returns the items to ADD
  (or an empty list to leave the channel untouched).

Node I/O contract (field -> producer/consumer):

    intent_understanding      : intent, confidence, entities, plan, errors
    supervisor_router         : route, plan, errors
    sql_execution             : sql, sql_result, tool_calls, evidence, errors
    rag_retrieval            : retrieved_context, tool_calls, evidence, errors
    multi_tool_execution      : tool_results, tool_calls, evidence, errors, status
    clarification             : answer, errors
    answer_generation        : answer, evidence, sql, tool_calls, latency
"""

from __future__ import annotations

import time
from typing import Annotated, Any, TypedDict, get_type_hints
from uuid import uuid4

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Structured value types
# ---------------------------------------------------------------------------


class ToolCallRecord(BaseModel):
    """One tool invocation, as recorded in ``tool_calls``."""

    tool: str
    ok: bool
    input: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    evidence_ref: str | None = None
    duration_ms: float = 0.0
    audit_id: str = ""


class SQLResultPayload(BaseModel):
    """Structured SQL execution result (see src/core/sql_executor.py)."""

    sql: str
    columns: list[str] = Field(default_factory=list)
    rows: list[Any] = Field(default_factory=list)
    row_count: int = 0
    execution_time_ms: float = 0.0
    truncated: bool = False


class RetrievedChunk(BaseModel):
    """One RAG hit, source preserved (Phase 4 claim-evidence dependency).

    ``source`` holds the Milvus ``source`` field (e.g.
    ``finance/finance-0001-travel-reimbursement-policy``); the human-readable
    document title is carried in ``metadata["title"]`` so answers can cite it.
    """

    chunk_id: str
    text: str
    source: str  # source path / doc ref — never dropped
    metadata: dict[str, Any] = Field(default_factory=dict)
    score: float = 0.0


class ErrorRecord(BaseModel):
    """One recorded error (never crashes the pipeline; answer stays honest)."""

    stage: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class EvidenceItem(BaseModel):
    """Unified evidence item shared by SQL and RAG results.

    ``evidence_id`` is stable across reruns so that Phase 4
    claim-evidence verification and Phase 5 evaluation can reference it.
    """

    evidence_id: str
    source_type: str = Field(description="duckdb | milvus | fake (Phase 2.1)")
    source_ref: str = Field(description="executed SQL, or milvus:chunk_id")
    content: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    score: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


# Short alias used in tests and docs.
Evidence = EvidenceItem

# ---------------------------------------------------------------------------
# LangGraph channel reducers
# ---------------------------------------------------------------------------


def _append(current: list[Any], update: list[Any]) -> list[Any]:
    """Append-style reducer: nodes return items to ADD, not the full list."""
    if not update:
        return current
    return list(current or []) + list(update)


# ---------------------------------------------------------------------------
# AgentState
# ---------------------------------------------------------------------------


class AgentState(TypedDict, total=False):
    """LangGraph state shared by every node of the task pipeline.

    ``total=False`` because nodes add keys incrementally; :func:`make_state`
    initialises every field up front so nothing is ever missing at runtime.
    """

    # --- task -------------------------------------------------------------
    request_id: str
    user_query: str
    conversation: Annotated[list[dict[str, str]], _append]

    # --- intent understanding ----------------------------------------------
    intent: str  # data_query | knowledge_query | relationship_query | complex_analysis | clarification
    confidence: float
    entities: Annotated[list[dict[str, Any]], _append]
    plan: str  # short human-readable execution plan (router-owned)

    # --- routing -------------------------------------------------------------
    route: str  # sql | rag | kg | analysis | multi_tool | sql_rag | clarification
    route_confidence: float
    # Phase 3 Task-Adaptive Routing: structured decision + full audit trace.
    # routing_decision: RoutingDecision.model_dump();
    # routing_trace: {task_profile, candidates, selected_tools, route_type,
    #                 reason, confidence, kg_plans, timestamp, latency_ms}
    #                 — no secrets.
    routing_decision: dict[str, Any]
    routing_trace: dict[str, Any]
    tools_selected: Annotated[list[str], _append]

    # --- execution -------------------------------------------------------------
    tool_calls: Annotated[list[ToolCallRecord], _append]
    errors: Annotated[list[ErrorRecord], _append]
    sql: str
    sql_result: SQLResultPayload | None
    # KG execution result lifted by the multi-tool orchestrator, so the answer
    # node can turn graph records into prose (same contract as sql_result /
    # retrieved_context).  Shape: {template_id, query_type, rows, records}.
    kg_result: dict[str, Any]

    # --- retrieval -------------------------------------------------------------
    retrieved_context: Annotated[list[RetrievedChunk], _append]

    # --- evidence -------------------------------------------------------------
    evidence: Annotated[list[EvidenceItem], _append]

    # --- Phase 4 claim-evidence verification (append channels, no overwrite)
    # claims: Claims extracted from the generated answer (claim_extraction).
    # evidence_v4: normalised Phase 4 Evidence records (evidence_collection).
    # verification_results: one VerificationResult per claim (verification).
    claims: Annotated[list[dict[str, Any]], _append]
    evidence_v4: Annotated[list[dict[str, Any]], _append]
    verification_results: Annotated[list[dict[str, Any]], _append]
    # verification_summary is a derived dict written by the verification
    # node; last-write-wins (not appendable).
    verification_summary: dict[str, Any]
    # answer_guard verdict written last (Phase 4 commit 4)
    guard_decision: dict[str, Any]
    # User-safe citation list assembled by answer_guard (doc titles / chunk
    # refs / tables / KG templates).  Exposed by the API as `sources`.  It
    # MUST be declared here: LangGraph silently drops any key a node returns
    # that is not part of the state schema, so an undeclared key would make
    # `sources` come back empty on every run.
    answer_sources: list[dict[str, Any]]

    # --- output -------------------------------------------------------------
    answer: str
    latency: dict[str, float]  # stage name -> ms (observability-owned)
    status: str  # completed | completed_no_evidence | completed_fallback | ...
    # Phase 3 multi-tool execution: uniform results from every tool run in
    # the plan (a failing tool does NOT overwrite earlier successful ones).
    tool_results: Annotated[list[dict[str, Any]], _append]


# Channels whose reducer is :func:`_append`, derived from the annotations above
# so this can never drift from AgentState.
#
# A consumer that folds node deltas *itself* (LangGraph's ``stream_mode=
# "updates"`` hands out the raw per-node return, with no reducer applied — see
# ``langgraph/pregel/_io.py::map_output_updates``) MUST merge these with
# ``existing + delta`` instead of assigning.  Assigning keeps only the last
# writer's items and silently drops every earlier node's (the SSE route did
# exactly that: the stored report lost the SQL/KG evidence).
#
# ``get_type_hints`` (not ``__annotations__``) because this module uses
# ``from __future__ import annotations``: the raw annotations are strings, so
# their ``__metadata__`` is unreachable and the set would come out empty.
APPEND_CHANNELS: frozenset[str] = frozenset(
    name
    for name, hint in get_type_hints(AgentState, include_extras=True).items()
    if _append in getattr(hint, "__metadata__", ())
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_state(user_query: str, *, request_id: str | None = None) -> AgentState:
    """Create a fresh, fully-initialised state (graph entry and tests)."""
    return {
        # Millisecond timestamps alone collide under concurrent requests (or a
        # double submit), and the task history is keyed by request_id — the
        # second run silently overwrote the first.  The random suffix keeps
        # the readable prefix while making collisions negligible.
        "request_id": request_id or f"req-{int(time.time() * 1000)}-{uuid4().hex[:8]}",
        "user_query": user_query,
        "conversation": [],
        "intent": "",
        "confidence": 0.0,
        "entities": [],
        "plan": "",
        "route": "",
        "route_confidence": 0.0,
        "routing_decision": {},
        "routing_trace": {},
        "tools_selected": [],
        "tool_calls": [],
        "errors": [],
        "sql": "",
        "sql_result": None,
        "kg_result": {},
        "retrieved_context": [],
        "evidence": [],
        "claims": [],
        "evidence_v4": [],
        "verification_results": [],
        "verification_summary": {},
        "guard_decision": {},
        "answer_sources": [],
        "answer": "",
        "latency": {},
        "status": "",
        "tool_results": [],
    }


__all__ = [
    "APPEND_CHANNELS",
    "AgentState",
    "ErrorRecord",
    "EvidenceItem",
    "RetrievedChunk",
    "SQLResultPayload",
    "ToolCallRecord",
    "make_state",
]
