"""Phase 0.6 real-Neo4j integration: NL question -> KG plan -> execution.

Skipped unless ``NEO4J_INTEGRATION=1`` (with ``NEO4J_PASSWORD`` and a loaded
graph).  Entity ids are discovered from the live graph first, so the test
never hard-codes a fixture that may be absent.

Covers the four relationship directions requested by Phase 0.6:

- customer -> order (template exists, must work);
- order -> item (template exists, must work);
- order -> customer (no template -> recorded coverage gap);
- supplier -> product (no template -> recorded coverage gap).
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import MagicMock

import pytest

from src.core.kg_planner import KGQueryPlanner
from src.core.neo4j_client import Neo4jClient
from src.core.state import make_state
from src.nodes.answer_generation import AnswerGenerationNode
from src.nodes.evidence_collection import collect_evidence
from src.nodes.multi_tool_execution import MultiToolExecutionNode
from src.nodes.task_router import TaskRouterNode
from src.tools.kg_tool import KGTool

pytestmark = [
    pytest.mark.integration,
    pytest.mark.slow,
    pytest.mark.skipif(
        os.environ.get("NEO4J_INTEGRATION") != "1",
        reason="set NEO4J_INTEGRATION=1 (with a running Neo4j + NEO4J_PASSWORD) to enable",
    ),
]


@pytest.fixture(scope="module")
def neo4j() -> Any:
    client = Neo4jClient()
    yield client
    client.close()


def _one(client: Neo4jClient, cypher: str) -> dict[str, Any]:
    result = client.execute_readonly(cypher)
    assert result.records, f"graph has no data for discovery query: {cypher}"
    return result.records[0]


def _router() -> TaskRouterNode:
    # Rule lane only; the fake LLM is never expected to be called.
    return TaskRouterNode(
        llm=MagicMock(),
        kg_planner=KGQueryPlanner(),
        min_confidence=0.3,
    )


def _execute(decision: dict[str, Any], question: str) -> dict[str, Any]:
    kg = KGTool()
    try:
        node = MultiToolExecutionNode(
            sql_node=MagicMock(), rag_tool=MagicMock(), kg_tool=kg,
        )
        state = {**make_state(question), "routing_decision": decision}
        return dict(node.run(state))
    finally:
        kg.close()


class TestLiveRelationshipRouting:
    def test_customer_to_orders(self, neo4j: Neo4jClient) -> None:
        row = _one(
            neo4j,
            "MATCH (c:Customer)-[:PLACED]->(o:Order) "
            "RETURN c.customer_id AS customer_id LIMIT 1",
        )
        customer_id = int(row["customer_id"])
        question = f"客户 ID {customer_id} 下过哪些订单？"

        out = _router().run(
            {**make_state(question), "intent": "relationship_query", "confidence": 0.9}
        )
        assert out["route"] == "kg"
        step = out["routing_decision"]["execution_plan"][0]
        assert step["template_id"] == "customer_orders"
        assert step["parameters"] == {"customer_id": customer_id}

        executed = _execute(out["routing_decision"], question)
        assert executed["tool_results"][0]["success"] is True
        records = executed["kg_result"]["records"]
        assert records, "live customer must have at least one order"
        assert executed["kg_result"]["resolved_parameters"] == {"customer_id": customer_id}

    def test_order_to_items(self, neo4j: Neo4jClient) -> None:
        row = _one(
            neo4j,
            "MATCH (o:Order)-[:HAS_LINE]->(i:StockItem) "
            "RETURN o.order_id AS order_id LIMIT 1",
        )
        order_id = int(row["order_id"])
        question = f"订单 {order_id} 包含哪些产品？"

        out = _router().run(
            {**make_state(question), "intent": "relationship_query", "confidence": 0.9}
        )
        assert out["route"] == "kg"
        step = out["routing_decision"]["execution_plan"][0]
        assert step["template_id"] == "order_items"
        assert step["parameters"] == {"order_id": order_id}

        executed = _execute(out["routing_decision"], question)
        assert executed["tool_results"][0]["success"] is True
        assert executed["kg_result"]["records"]

    def test_customer_orders_stream_over_sse(self, neo4j: Neo4jClient) -> None:
        """Full API -> router -> Neo4j -> evidence -> SSE contract."""
        row = _one(
            neo4j,
            "MATCH (c:Customer)-[:PLACED]->(o:Order) "
            "RETURN c.customer_id AS customer_id LIMIT 1",
        )
        customer_id = int(row["customer_id"])
        question = f"客户 ID {customer_id} 下过哪些订单？"

        # The API module creates its app at import time; force the hermetic
        # fake RAG backend BEFORE importing it so this test never downloads
        # an embedding model.  Neo4j stays real (credentials from the env).
        previous = os.environ.get("EAE_RAG_BACKEND")
        os.environ["EAE_RAG_BACKEND"] = "fake"
        try:
            import json

            from fastapi.testclient import TestClient

            from src.api.main import create_app

            with TestClient(create_app()) as client:
                response = client.post("/api/chat/stream", json={"message": question})
        finally:
            if previous is None:
                os.environ.pop("EAE_RAG_BACKEND", None)
            else:
                os.environ["EAE_RAG_BACKEND"] = previous

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")

        events: list[dict[str, Any]] = []
        for block in response.text.split("\n\n"):
            for line in block.split("\n"):
                if line.startswith("data:"):
                    events.append(json.loads(line[5:].strip()))

        assert not [e for e in events if e["type"] == "error"]
        routing = next(e for e in events if e["type"] == "routing")
        assert routing["payload"]["route"] == "kg"
        plan = routing["payload"]["routing_trace"]["kg_plans"][0]["plan"][0]
        assert plan["template_id"] == "customer_orders"
        assert plan["parameters"] == {"customer_id": customer_id}

        tool = next(e for e in events if e["type"] == "tool_completed")
        kg_calls = [c for c in tool["payload"]["tool_calls"] if c["tool"] == "kg"]
        assert kg_calls and kg_calls[0]["ok"] is True
        assert kg_calls[0]["input"]["template_id"] == "customer_orders"

        collected = next(e for e in events if e["step"] == "evidence_collection")
        kg_evidence = [
            item for item in collected["payload"]["evidence_v4"]
            if item["source_type"] == "kg"
        ]
        assert kg_evidence
        assert kg_evidence[0]["provenance"]["template_id"] == "customer_orders"
        assert kg_evidence[0]["provenance"]["resolved_parameters"] == {
            "customer_id": customer_id,
        }

        completed = next(e for e in events if e["type"] == "completed")
        assert completed["payload"]["route"] == "kg"
        assert completed["payload"]["intent"] == "relationship_query"
        assert "total_ms" in completed["payload"]["latency"]
        completed_evidence = [
            item for item in completed["payload"]["evidence"]
            if item["source_type"] == "kg"
        ]
        assert completed_evidence, "completed SSE payload lost the KG evidence"
        assert completed_evidence[0]["payload"]["template_id"] == "customer_orders"

    def test_customer_evidence_flows_to_answer(self, neo4j: Neo4jClient) -> None:
        row = _one(
            neo4j,
            "MATCH (c:Customer)-[:PLACED]->(:Order) "
            "RETURN c.customer_id AS customer_id LIMIT 1",
        )
        customer_id = int(row["customer_id"])
        question = f"客户 ID {customer_id} 下过哪些订单？"
        routed = _router().run(
            {**make_state(question), "intent": "relationship_query", "confidence": 0.9}
        )
        executed = _execute(routed["routing_decision"], question)

        state = {**make_state(question), **executed}
        evidence = collect_evidence(state)
        kg_evidence = [e for e in evidence if e.source_type == "kg"]
        assert kg_evidence, "KG execution must produce Phase 4 evidence"
        assert kg_evidence[0].provenance["template_id"] == "customer_orders"
        assert kg_evidence[0].provenance["resolved_parameters"]["customer_id"] == customer_id

        llm = MagicMock()
        llm.generate.return_value = "根据图谱结果，该客户有订单。"
        answer_state = {
            **make_state(question),
            **executed,
            "intent": "relationship_query",
            "route": routed["route"],
        }
        answer = AnswerGenerationNode(llm=llm).run(answer_state)
        assert answer["answer"]
        assert "customer_orders" in llm.generate.call_args.args[1]


class TestLiveTemplateCoverageGaps:
    """Directions with no template must be reported, never fabricated."""

    def test_order_to_customer_is_a_coverage_gap(self, neo4j: Neo4jClient) -> None:
        row = _one(
            neo4j,
            "MATCH (c:Customer)-[:PLACED]->(o:Order) "
            "RETURN o.order_id AS order_id LIMIT 1",
        )
        order_id = int(row["order_id"])
        question = f"订单 {order_id} 属于哪个客户？"

        result = KGQueryPlanner().plan(question)
        assert result.status != "planned"
        assert result.error_code == "unsupported_relationship"
        assert result.plan is None

        routed = _router().run(
            {**make_state(question), "intent": "relationship_query", "confidence": 0.9}
        )
        assert routed["route"] == "clarification"
        assert routed["routing_trace"]["kg_plans"][0]["status"] == "unsupported"

    def test_supplier_to_product_is_a_coverage_gap(self, neo4j: Neo4jClient) -> None:
        row = _one(
            neo4j,
            "MATCH (s:Supplier)-[:SUPPLIED_BY]-(:StockItem) "
            "RETURN s.supplier_id AS supplier_id LIMIT 1",
        )
        supplier_id = int(row["supplier_id"])
        question = f"供应商 ID {supplier_id} 供应了哪些产品？"

        result = KGQueryPlanner().plan(question)
        assert result.status == "rejected"
        assert result.error_code == "unsupported_relationship"
        assert result.plan is None

        routed = _router().run(
            {**make_state(question), "intent": "relationship_query", "confidence": 0.9}
        )
        assert routed["route"] == "clarification"
        audit = routed["routing_trace"]["kg_plans"][0]
        assert audit["status"] == "unsupported"
        assert audit["error_code"] == "unsupported_relationship"
