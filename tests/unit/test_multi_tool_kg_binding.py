"""Phase 0.6 executor tests: bounded KG parameter binding + trace fields."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from src.core.state import make_state
from src.nodes.multi_tool_execution import MultiToolExecutionNode


def _decision(plan: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "route_type": "kg",
        "tools": ["kg"],
        "execution_plan": plan,
        "reason": "test",
        "confidence": 0.9,
        "requires_clarification": False,
    }


def _kg_tool() -> MagicMock:
    tool = MagicMock()

    def run(*, template_id: str, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
        if template_id == "find_customer_by_name":
            return {
                "success": True,
                "rows": 1,
                "data": [{"c": {"Customer": {"customer_id": 11000, "name": "Jon V Yang"}}}],
                "query_type": template_id,
                "template_id": template_id,
                "template_name": "find customer",
                "latency_ms": 1.0,
            }
        return {
            "success": True,
            "rows": 1,
            "data": [{"order": {"Order": {"order_id": 1}}}],
            "query_type": template_id,
            "template_id": template_id,
            "template_name": "customer orders",
            "latency_ms": 1.0,
        }

    tool.run.side_effect = run
    return tool


@pytest.mark.unit
class TestFromStepBinding:
    def test_binding_resolves_upstream_id(self) -> None:
        kg = _kg_tool()
        node = MultiToolExecutionNode(
            sql_node=MagicMock(), rag_tool=MagicMock(), kg_tool=kg,
        )
        state = {**make_state("客户「Jon V Yang」下过哪些订单？"), "routing_decision": _decision([
            {
                "step": 1, "tool": "kg", "template_id": "find_customer_by_name",
                "parameters": {"name": "Jon V Yang"},
            },
            {
                "step": 2, "tool": "kg", "template_id": "customer_orders",
                "parameters": {"customer_id": {"$from_step": 1, "field": "customer_id"}},
                "depends_on": [1],
            },
        ])}
        out = node.run(state)
        assert [tr["success"] for tr in out["tool_results"]] == [True, True]
        second_call = kg.run.call_args_list[1]
        assert second_call.kwargs["template_id"] == "customer_orders"
        assert second_call.kwargs["parameters"] == {"customer_id": 11000}
        assert out["kg_result"]["resolved_parameters"] == {"customer_id": 11000}
        assert out["kg_result"]["parameters"] == {
            "customer_id": {"$from_step": 1, "field": "customer_id"},
        }

    def test_ambiguous_upstream_is_rejected(self) -> None:
        kg = _kg_tool()
        kg.run.side_effect = None
        kg.run.side_effect = [
            {
                "success": True, "rows": 2,
                "data": [
                    {"c": {"Customer": {"customer_id": 1}}},
                    {"c": {"Customer": {"customer_id": 2}}},
                ],
                "template_id": "find_customer_by_name",
            },
            {"success": True, "rows": 0, "data": [], "template_id": "customer_orders"},
        ]
        node = MultiToolExecutionNode(
            sql_node=MagicMock(), rag_tool=MagicMock(), kg_tool=kg,
        )
        state = {**make_state("客户「Same Name」的订单"), "routing_decision": _decision([
            {
                "step": 1, "tool": "kg", "template_id": "find_customer_by_name",
                "parameters": {"name": "Same Name"},
            },
            {
                "step": 2, "tool": "kg", "template_id": "customer_orders",
                "parameters": {"customer_id": {"$from_step": 1, "field": "customer_id"}},
                "depends_on": [1],
            },
        ])}
        out = node.run(state)
        assert out["tool_results"][0]["success"] is True
        assert out["tool_results"][1]["success"] is False
        assert out["tool_results"][1]["error"].startswith("unresolved_binding")
        assert kg.run.call_count == 1  # the second query never ran

    def test_failed_upstream_binding_is_rejected(self) -> None:
        kg = _kg_tool()
        kg.run.side_effect = None
        kg.run.return_value = {"success": False, "rows": 0, "error": {"code": "neo4j_error"}}
        node = MultiToolExecutionNode(
            sql_node=MagicMock(), rag_tool=MagicMock(), kg_tool=kg,
        )
        state = {**make_state("客户「X」的订单"), "routing_decision": _decision([
            {"step": 1, "tool": "kg", "template_id": "find_customer_by_name",
             "parameters": {"name": "X"}},
            {"step": 2, "tool": "kg", "template_id": "customer_orders",
             "parameters": {"customer_id": {"$from_step": 1, "field": "customer_id"}},
             "depends_on": [1]},
        ])}
        out = node.run(state)
        # Dependency gate skips step 2 when step 1 fails.
        assert out["tool_results"][1]["success"] is False
        assert "skipped_upstream_failed" in out["tool_results"][1]["error"]


@pytest.mark.unit
class TestTemplateTraceAndLifecycle:
    def test_tool_call_input_records_template_and_parameters(self) -> None:
        kg = _kg_tool()
        node = MultiToolExecutionNode(
            sql_node=MagicMock(), rag_tool=MagicMock(), kg_tool=kg,
        )
        state = {**make_state("客户 ID 11091 下过哪些订单？"), "routing_decision": _decision([
            {"step": 1, "tool": "kg", "template_id": "customer_orders",
             "parameters": {"customer_id": 11091}},
        ])}
        out = node.run(state)
        call = out["tool_calls"][0]
        assert call.input["template_id"] == "customer_orders"
        assert call.input["parameters"] == {"customer_id": 11091}

    def test_injected_tool_is_not_closed(self) -> None:
        kg = _kg_tool()
        node = MultiToolExecutionNode(
            sql_node=MagicMock(), rag_tool=MagicMock(), kg_tool=kg,
        )
        state = {**make_state("x"), "routing_decision": _decision([
            {"step": 1, "tool": "kg", "template_id": "customer_orders",
             "parameters": {"customer_id": 1}},
        ])}
        node.run(state)
        kg.close.assert_not_called()

    def test_dynamic_relationship_template_uses_validated_helper(self) -> None:
        kg = _kg_tool()
        kg.query_relation_exists.return_value = {
            "success": True, "rows": 1, "data": [{"exists": True}],
            "template_id": "relationship_exists",
        }
        node = MultiToolExecutionNode(
            sql_node=MagicMock(), rag_tool=MagicMock(), kg_tool=kg,
        )
        params = {
            "from_label": "Customer", "from_key": "customer_id", "from_value": 1,
            "rel_type": "PLACED", "to_label": "Order", "to_key": "order_id", "to_value": 2,
        }
        state = {**make_state("关系是否存在"), "routing_decision": _decision([
            {"step": 1, "tool": "kg", "template_id": "relationship_exists",
             "parameters": params},
        ])}
        out = node.run(state)
        assert out["tool_results"][0]["success"] is True
        kg.query_relation_exists.assert_called_once_with(**params)
