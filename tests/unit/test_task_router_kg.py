"""Phase 0.6 TaskRouter tests: natural-language KG routing and fallbacks."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from src.core.kg_planner import KGQueryPlanner
from src.core.state import make_state
from src.nodes.task_router import TaskProfileProposal, TaskRouterNode


def _llm(profile: TaskProfileProposal | None = None) -> MagicMock:
    llm = MagicMock()
    llm.generate_structured.return_value = profile or TaskProfileProposal(
        task_type="knowledge_lookup", requires_unstructured_knowledge=True,
    )
    return llm


def _router(llm: MagicMock | None = None) -> TaskRouterNode:
    llm = llm or _llm()
    return TaskRouterNode(
        llm=llm,
        kg_planner=KGQueryPlanner(llm=llm),
        min_confidence=0.3,
    )


def _run(question: str, intent: str, confidence: float, llm: MagicMock | None = None) -> dict[str, Any]:
    node = _router(llm)
    state = make_state(question)
    state.update({"intent": intent, "confidence": confidence})
    return dict(node.run(state))


def _kg_steps(out: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        step for step in out["routing_decision"]["execution_plan"]
        if step["tool"] == "kg"
    ]


@pytest.mark.unit
class TestKgSingleTool:
    def test_relationship_query_routes_to_kg_with_template(self) -> None:
        out = _run("客户 ID 11091 下过哪些订单？", "relationship_query", 0.9)
        assert out["route"] == "kg"
        assert out["tools_selected"] == ["kg"]
        steps = _kg_steps(out)
        assert len(steps) == 1
        assert steps[0]["template_id"] == "customer_orders"
        assert steps[0]["parameters"] == {"customer_id": 11091}

    def test_template_is_recorded_in_trace(self) -> None:
        out = _run("客户 ID 11091 属于哪个客户类别？", "relationship_query", 0.9)
        audit = out["routing_trace"]["kg_plans"][0]
        assert audit["status"] == "applied"
        assert audit["source"] == "rule"
        assert audit["plan"][0]["template_id"] == "customer_buying_group"

    def test_two_step_name_plan_is_expanded_and_linked(self) -> None:
        out = _run("客户「Jon V Yang」下过哪些订单？", "relationship_query", 0.9)
        steps = _kg_steps(out)
        assert [s["template_id"] for s in steps] == [
            "find_customer_by_name", "customer_orders",
        ]
        assert steps[1]["depends_on"] == [steps[0]["step"]]
        assert steps[1]["parameters"]["customer_id"] == {
            "$from_step": steps[0]["step"], "field": "customer_id",
        }


@pytest.mark.unit
class TestKgMultiTool:
    def test_sql_plus_kg(self) -> None:
        out = _run(
            "统计客户 ID 11091 的订单金额并关联客户-订单关系",
            "relationship_query", 0.9,
        )
        assert out["route"] == "multi_tool"
        assert set(out["tools_selected"]) == {"sql", "kg"}
        tools = [s["tool"] for s in out["routing_decision"]["execution_plan"]]
        assert tools == ["sql", "kg"]

    def test_rag_plus_kg(self) -> None:
        out = _run(
            "客户 ID 11091 下过哪些订单？请结合制度说明",
            "relationship_query", 0.9,
        )
        assert out["route"] == "multi_tool"
        assert set(out["tools_selected"]) == {"rag", "kg"}

    def test_complex_analysis_with_relationship_signal_adds_kg(self) -> None:
        out = _run(
            "结合制度说明客户 ID 11091 下过哪些订单",
            "complex_analysis", 0.95,
        )
        assert out["route"] == "multi_tool"
        assert "kg" in out["tools_selected"]
        assert "rag" in out["tools_selected"]

    def test_multi_tool_drops_kg_when_no_template(self) -> None:
        out = _run(
            "统计供应商 ID 1 供应了哪些产品，并给出产品金额趋势",
            "relationship_query", 0.9,
        )
        # KG direction is unsupported; SQL must survive without fabricating KG.
        assert out["route"] == "sql"
        assert out["tools_selected"] == ["sql"]
        audit = out["routing_trace"]["kg_plans"][0]
        assert audit["status"] == "degraded"


@pytest.mark.unit
class TestNonKgRegressions:
    def test_plain_data_query_does_not_route_to_kg(self) -> None:
        out = _run("统计最近三个月的销售额", "data_query", 0.95)
        assert out["route"] == "sql"
        assert "kg" not in out["tools_selected"]
        assert out["routing_trace"]["kg_plans"] == []

    def test_knowledge_query_stays_rag(self) -> None:
        out = _run("报销政策是什么？", "knowledge_query", 0.95)
        assert out["route"] == "rag"
        assert out["routing_trace"]["kg_plans"] == []

    def test_clarification_stays_clarification(self) -> None:
        out = _run("我们的大客户有哪些？", "clarification", 0.95)
        assert out["route"] == "clarification"
        assert out["tools_selected"] == []


@pytest.mark.unit
class TestSafetyFallbacks:
    def test_high_confidence_relationship_without_template_clarifies(self) -> None:
        out = _run("供应商 ID 1 供应了哪些产品？", "relationship_query", 0.9)
        assert out["route"] == "clarification"
        assert out["tools_selected"] == []
        audit = out["routing_trace"]["kg_plans"][0]
        assert audit["status"] == "unsupported"
        assert audit["error_code"] == "unsupported_relationship"

    def test_low_confidence_relationship_falls_back_to_sql(self) -> None:
        profile = TaskProfileProposal(
            task_type="relationship_query",
            requires_relationship_reasoning=True,
        )
        out = _run(
            "供应商 ID 1 供应了哪些产品？", "relationship_query", 0.7,
            llm=_llm(profile),
        )
        assert out["route"] == "sql"
        assert out["tools_selected"] == ["sql"]
        audit = out["routing_trace"]["kg_plans"][0]
        assert audit["status"] == "fallback"

    def test_ambiguous_profile_clarifies(self) -> None:
        profile = TaskProfileProposal(task_type="ambiguous_task", ambiguity=0.95)
        out = _run("看一下客户的东西", "", 0.0, llm=_llm(profile))
        assert out["route"] == "clarification"
        assert out["routing_decision"]["requires_clarification"] is True

    def test_missing_parameter_is_never_executed(self) -> None:
        out = _run("客户下过哪些订单？", "relationship_query", 0.9)
        assert out["route"] == "clarification"
        assert out["routing_decision"]["execution_plan"] == []
