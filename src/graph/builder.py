"""Graph builder — assemble the task pipeline StateGraph.

Wiring (docs/ROADMAP.md)::

    Phase 2.4 (phase3=False)::
        START -> intent -> route -> sql/rag -> answer -> END

    Phase 4 (phase4=True)::
        START -> intent -> route
               -> (phase3: execute / else sql+rag)
               -> answer_generation
               -> claim_extraction
               -> evidence_collection
               -> verification
               -> answer_guard
               -> END

``phase4`` is independent of ``phase3``: verification is a *post-hoc
result-checking layer* and only needs ``answer`` + the evidence that
produced it.  It never re-routes and never re-invokes tools.
"""

from __future__ import annotations

from typing import Any, cast

from langgraph.graph import END, START, StateGraph

from src.core.embedder import create_embedder
from src.core.llm_client import LLMClient
from src.core.observability import observe, set_task_latencies
from src.core.state import AgentState, make_state
from src.nodes.answer_generation import AnswerGenerationNode
from src.nodes.answer_guard import AnswerGuardNode
from src.nodes.claim_extraction import ClaimExtractionNode
from src.nodes.clarification import ClarificationNode
from src.nodes.evidence_collection import EvidenceCollectionNode
from src.nodes.intent_understanding import IntentUnderstandingNode
from src.nodes.multi_tool_execution import MultiToolExecutionNode
from src.nodes.rag_retrieval import RAGRetrievalNode
from src.nodes.sql_execution import SQLExecutionNode
from src.nodes.supervisor_router import SupervisorRouterNode
from src.nodes.task_router import TaskRouterNode
from src.nodes.verification import VerificationNode
from src.tools.rag_tool import RAGTool

# --- Internal node names ----------------------------------------------------
# LangGraph 0.3.x rejects a node whose name equals a state channel key
# (``AgentState`` has ``intent`` / ``route`` / ``sql`` / ``answer``).  The
# public contract is the *SSE step name*, not the internal graph node name, so
# the graph uses names that cannot collide and ``chat_stream.py`` maps them
# back to the legacy step names before emitting events.  Do not rename these
# back without checking LangGraph's add_node() validation.
NODE_INTENT = "intent_understanding"
NODE_ROUTE = "supervisor_route"
NODE_SQL = "sql_execution"
NODE_RAG = "rag_retrieval"
NODE_ANSWER = "answer_generation"
NODE_CLARIFY = "clarify"
NODE_EXECUTE = "execute"


def build_graph(
    backend: str | None = None,
    rag_top_k: int = 5,
    store_override: Any | None = None,
    retrieval_mode: str = "hybrid",
    phase3: bool = False,
    phase4: bool = False,
    router_node: Any | None = None,
    executor_node: Any | None = None,
) -> Any:
    """Build the task pipeline.

    ``phase3=False`` (default) preserves the Phase 2.4 wiring exactly.
    ``phase3=True`` swaps in the Task-Adaptive Dynamic Router
    (:class:`TaskRouterNode`) and the multi-tool orchestrator
    (:class:`MultiToolExecutionNode`).
    ``phase4=True`` appends the Claim-Evidence Verification tail
    (claim_extraction -> evidence_collection -> verification ->
    answer_guard).  ``phase4`` may be combined with either ``phase3``
    value.
    """
    llm = LLMClient()
    if store_override is not None:
        rag_tool = RAGTool(store=store_override, retrieval_mode=retrieval_mode)
    else:
        rag_tool = RAGTool(backend=backend, retrieval_mode=retrieval_mode)

    intent_node = IntentUnderstandingNode(llm)
    sql_node = SQLExecutionNode(llm=llm)
    rag_node = RAGRetrievalNode(rag_tool, top_k=rag_top_k, backend=backend, retrieval_mode=retrieval_mode)
    answer_node = AnswerGenerationNode(llm)
    clarify_node = ClarificationNode()

    graph: StateGraph = StateGraph(AgentState)

    # -- nodes ----------------------------------------------------------------
    graph.add_node(NODE_INTENT, lambda s: cast(AgentState, dict(intent_node.run(s))))
    graph.add_node(NODE_ANSWER, lambda s: cast(AgentState, dict(answer_node.run(s))))
    graph.add_node(NODE_CLARIFY, lambda s: cast(AgentState, dict(clarify_node.run(s))))
    graph.add_edge(START, NODE_INTENT)
    graph.add_edge(NODE_CLARIFY, END)

    # Phase 4 tail (shared by both base wirings)
    if phase4:
        embedder = None
        if backend == "fake":
            # Test mode: never touch the real BGE-M3 model (or attempt a
            # HuggingFace download).  The deterministic hash embedder keeps
            # the verification path hermetic, matching the fake vector store.
            from src.core.embedder import HashEmbedder

            embedder = HashEmbedder()
        else:
            try:
                embedder = create_embedder()
            except Exception:  # noqa: BLE001 - embedding unavailable: lexical fallback
                embedder = None
        claim_node = ClaimExtractionNode(llm=llm)
        evidence_node = EvidenceCollectionNode()
        verification_node = VerificationNode(llm=llm, embedder=embedder)
        guard_node = AnswerGuardNode()

        graph.add_node("claim_extraction", lambda s: cast(AgentState, dict(claim_node.run(s))))
        graph.add_node("evidence_collection", lambda s: cast(AgentState, dict(evidence_node.run(s))))
        graph.add_node("verification", lambda s: cast(AgentState, dict(verification_node.run(s))))
        graph.add_node("answer_guard", lambda s: cast(AgentState, dict(guard_node.run(s))))
        graph.add_edge(NODE_ANSWER, "claim_extraction")
        graph.add_edge("claim_extraction", "evidence_collection")
        graph.add_edge("evidence_collection", "verification")
        graph.add_edge("verification", "answer_guard")
        graph.add_edge("answer_guard", END)

    if not phase3:
        router_node = SupervisorRouterNode()
        graph.add_node(NODE_ROUTE, lambda s: cast(AgentState, dict(router_node.run(s))))
        graph.add_node(NODE_SQL, lambda s: cast(AgentState, dict(sql_node.run(s))))
        graph.add_node(NODE_RAG, lambda s: cast(AgentState, dict(rag_node.run(s))))
        graph.add_edge(NODE_INTENT, NODE_ROUTE)

        def _after_route(state: AgentState) -> str:
            route = str(state.get("route", "clarification"))
            if route == "rag":
                return NODE_RAG
            if route in ("sql", "sql_rag"):
                return NODE_SQL
            return NODE_CLARIFY

        def _after_sql(state: AgentState) -> str:
            # sql_rag (complex_analysis) runs SQL THEN RAG; pure SQL stops.
            return NODE_RAG if str(state.get("route", "")) == "sql_rag" else NODE_ANSWER

        graph.add_conditional_edges(NODE_ROUTE, _after_route, [NODE_SQL, NODE_RAG, NODE_CLARIFY])
        graph.add_conditional_edges(NODE_SQL, _after_sql, [NODE_RAG, NODE_ANSWER])
        graph.add_edge(NODE_RAG, NODE_ANSWER)
        return graph.compile()

    # -- Phase 3: dynamic router + multi-tool orchestrator -------------------
    router_node = router_node or TaskRouterNode(llm=llm)
    executor_node = executor_node or MultiToolExecutionNode(
        sql_node=sql_node, rag_tool=rag_tool, llm=llm,
    )
    graph.add_node(NODE_ROUTE, lambda s: cast(AgentState, dict(router_node.run(s))))
    graph.add_node(NODE_EXECUTE, lambda s: cast(AgentState, dict(executor_node.run(s))))
    graph.add_edge(NODE_INTENT, NODE_ROUTE)

    def _after_route(state: AgentState) -> str:
        route = str(state.get("route", "clarification"))
        if route == "clarification":
            return NODE_CLARIFY
        return NODE_EXECUTE

    graph.add_conditional_edges(NODE_ROUTE, _after_route, [NODE_EXECUTE, NODE_CLARIFY])
    graph.add_edge(NODE_EXECUTE, NODE_ANSWER)
    return graph.compile()


class DigitalEmployee:
    """High-level entry point: run one natural-language task end to end.

    ``backend=None`` (default) uses the formal Milvus backend.  Pass
    ``backend="fake"`` explicitly for unit tests / test mode.
    ``phase3`` selects the Task-Adaptive Routing pipeline; ``phase4``
    appends the Claim-Evidence Verification tail.
    """

    def __init__(
        self,
        backend: str | None = None,
        rag_top_k: int = 5,
        retrieval_mode: str = "hybrid",
        phase3: bool = False,
        phase4: bool = False,
    ) -> None:
        self._graph = build_graph(
            backend=backend, rag_top_k=rag_top_k,
            retrieval_mode=retrieval_mode, phase3=phase3, phase4=phase4,
        )
        self.phase4 = phase4

    def run(
        self,
        user_query: str,
        *,
        request_id: str | None = None,
        department_id: str | None = None,
    ) -> AgentState:
        state: AgentState = make_state(user_query, request_id=request_id)
        set_task_latencies(state["latency"])

        # Phase 5.2: bind the task trace context / model task for the whole run
        # so model usage and tool-call hooks can attribute records without every
        # node carrying a request id.  Both are cheap no-ops when tracing off.
        from src.core.model_gateway import reset_model_task, set_model_task
        from src.trace.context import trace_scope
        from src.trace.runtime import get_trace_service

        trace = get_trace_service()
        resolved_request_id = str(state["request_id"])
        model_token = set_model_task(resolved_request_id)
        try:
            with trace_scope(
                request_id=resolved_request_id,
                task=user_query,
                department_id=department_id,
            ):
                trace.record_event(
                    "task_started",
                    status="running",
                    data={"question_chars": len(user_query)},
                )
                try:
                    # Wrap the whole run in one observe stage so ``total_ms`` is
                    # written into the latency table alongside the per-stage
                    # entries.
                    with observe("total_ms"):
                        result = self._graph.invoke(state)
                except Exception as exc:  # noqa: BLE001 - re-raised after tracing
                    trace.record_event(
                        "task_failed",
                        status="error",
                        data={"error": type(exc).__name__},
                    )
                    raise
                final = cast(AgentState, result)
                trace.record_event(
                    "task_finished",
                    status=str(final.get("status") or ""),
                    data={
                        "route": str(final.get("route") or ""),
                        "answer_chars": len(str(final.get("answer") or "")),
                        "total_ms": (final.get("latency") or {}).get("total_ms"),
                        "tool_calls": len(final.get("tool_calls") or []),
                    },
                )
                return final
        finally:
            reset_model_task(model_token)


__all__ = ["DigitalEmployee", "build_graph"]
