"""Unit tests for the Phase 0.6 KG template planner (no Neo4j required)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.core.kg_planner import (
    KGPlanningError,
    KGPlanProposal,
    KGPlanStep,
    KGProposalStep,
    KGQueryPlanner,
    extract_entity_ids,
    extract_quoted_names,
)


def _fake_llm(proposal: KGPlanProposal | None = None, *, raises: bool = False) -> MagicMock:
    llm = MagicMock()
    if raises:
        llm.generate_structured.side_effect = RuntimeError("bad structured output")
    else:
        llm.generate_structured.return_value = proposal or KGPlanProposal()
    return llm


@pytest.mark.unit
class TestCatalogue:
    def test_planner_uses_fixed_read_only_catalogue(self) -> None:
        planner = KGQueryPlanner()
        ids = {entry["id"] for entry in planner.template_catalog()}
        assert len(ids) == 24
        assert "customer_orders" in ids
        assert "invoice_item_suppliers" in ids

    def test_dynamic_template_is_excluded_from_nl_planning(self) -> None:
        status = KGQueryPlanner().catalogue_status()
        assert status["all"] == 25
        assert status["excluded"] == ["relationship_exists"]

    def test_no_cypher_text_is_exposed(self) -> None:
        for entry in KGQueryPlanner().template_catalog():
            assert "cypher" not in entry


@pytest.mark.unit
class TestRulePlanning:
    @pytest.mark.parametrize(
        ("question", "template", "parameters"),
        [
            ("客户 ID 11091 下过哪些订单？", "customer_orders", {"customer_id": 11091}),
            (
                "客户 ID 11091 的订单发货了哪些库存商品？",
                "customer_order_item_paths",
                {"customer_id": 11091},
            ),
            (
                "客户 ID 11091 属于哪个客户类别？",
                "customer_buying_group",
                {"customer_id": 11091},
            ),
            (
                "哪些客户购买过供应商 ID 1 供应的商品？",
                "supplier_customers",
                {"supplier_id": 1},
            ),
            ("供应商 ID 1 的送货城市在哪里？", "supplier_city", {"supplier_id": 1}),
            ("客户 ID 2 的名称是什么？", "customer_by_id", {"customer_id": 2}),
            (
                "发票 43659 上的商品分别由哪些供应商提供？",
                "invoice_item_suppliers",
                {"invoice_id": 43659},
            ),
            ("发票 43659 包含哪些商品？", "invoice_lines", {"invoice_id": 43659}),
            ("订单 43659 包含哪些产品？", "order_items", {"order_id": 43659}),
            ("订单 43659 关联哪些发票？", "order_invoices", {"order_id": 43659}),
            ("商品 1 的供应商是谁？", "item_suppliers", {"stock_item_id": 1}),
            ("客户 ID 11000 的发票有哪些？", "customer_invoices", {"customer_id": 11000}),
        ],
    )
    def test_rule_plan(self, question: str, template: str, parameters: dict) -> None:
        result = KGQueryPlanner().plan(question)
        assert result.status == "planned"
        assert result.source == "rule"
        assert result.plan is not None
        assert result.plan.steps[0].template_id == template
        assert result.plan.steps[0].parameters == parameters

    def test_name_resolution_two_step_plan(self) -> None:
        result = KGQueryPlanner().plan("客户「Jon V Yang」下过哪些订单？")
        assert result.status == "planned"
        assert result.plan is not None
        assert [s.template_id for s in result.plan.steps] == [
            "find_customer_by_name", "customer_orders",
        ]
        assert result.plan.steps[1].parameters["customer_id"] == {
            "$from_step": 1, "field": "customer_id",
        }

    def test_id_wins_over_name_when_both_present(self) -> None:
        result = KGQueryPlanner().plan(
            "客户「Jon V Yang」（ID 11000）下过哪些订单？"
        )
        assert result.status == "planned"
        assert result.plan is not None
        assert len(result.plan.steps) == 1
        assert result.plan.steps[0].parameters == {"customer_id": 11000}

    def test_plain_sql_question_does_not_match(self) -> None:
        result = KGQueryPlanner().plan("统计最近三个月的销售额")
        assert result.status == "no_match"

    def test_knowledge_question_does_not_match(self) -> None:
        result = KGQueryPlanner().plan("报销政策是什么？")
        assert result.status == "no_match"

    def test_supplier_to_product_direction_is_not_fabricated(self) -> None:
        result = KGQueryPlanner().plan("供应商 ID 1 供应了哪些产品？")
        assert result.status == "rejected"
        assert result.error_code == "unsupported_relationship"
        assert result.plan is None


@pytest.mark.unit
class TestValidation:
    def test_missing_parameter_rejected(self) -> None:
        with pytest.raises(KGPlanningError) as exc:
            KGQueryPlanner().validate_plan(
                [KGPlanStep("customer_orders", {})], "客户下过哪些订单？"
            )
        assert exc.value.code == "missing_parameter"

    def test_unknown_template_rejected(self) -> None:
        with pytest.raises(KGPlanningError) as exc:
            KGQueryPlanner().validate_plan(
                [KGPlanStep("free_form_cypher", {"customer_id": 1})], "客户 ID 1"
            )
        assert exc.value.code == "unknown_template"

    def test_parameter_type_error_rejected(self) -> None:
        with pytest.raises(KGPlanningError) as exc:
            KGQueryPlanner().validate_plan(
                [KGPlanStep("customer_orders", {"customer_id": "abc"})], "客户 ID 11091"
            )
        assert exc.value.code == "invalid_parameter_type"

    def test_negative_id_rejected(self) -> None:
        with pytest.raises(KGPlanningError) as exc:
            KGQueryPlanner().validate_plan(
                [KGPlanStep("customer_orders", {"customer_id": -1})], "客户 ID -1"
            )
        assert exc.value.code == "invalid_parameter_type"

    def test_fabricated_id_rejected(self) -> None:
        with pytest.raises(KGPlanningError) as exc:
            KGQueryPlanner().validate_plan(
                [KGPlanStep("customer_orders", {"customer_id": 99999})],
                "这个客户的订单是什么？",
            )
        assert exc.value.code == "fabricated_id"

    def test_parameter_entity_mismatch_rejected(self) -> None:
        with pytest.raises(KGPlanningError) as exc:
            KGQueryPlanner().validate_plan(
                [KGPlanStep("customer_orders", {"customer_id": 1})],
                "客户 ID 2 下过哪些订单？",
            )
        assert exc.value.code == "parameter_entity_mismatch"

    def test_unknown_parameter_rejected(self) -> None:
        with pytest.raises(KGPlanningError) as exc:
            KGQueryPlanner().validate_plan(
                [KGPlanStep("customer_orders", {"customer_id": 1, "sql": "DROP"})],
                "客户 ID 1",
            )
        assert exc.value.code == "unknown_parameter"

    def test_binding_must_reference_find_step(self) -> None:
        steps = [
            KGPlanStep("customer_orders", {"customer_id": 1}),
            KGPlanStep(
                "customer_buying_group",
                {"customer_id": {"$from_step": 1, "field": "customer_id"}},
                depends_on=[1],
            ),
        ]
        with pytest.raises(KGPlanningError) as exc:
            KGQueryPlanner().validate_plan(steps, "客户 ID 1 属于哪个类别？")
        assert exc.value.code == "invalid_binding"

    def test_binding_to_future_step_rejected(self) -> None:
        steps = [
            KGPlanStep(
                "customer_orders",
                {"customer_id": {"$from_step": 2, "field": "customer_id"}},
            ),
            KGPlanStep("find_customer_by_name", {"name": "Jon V Yang"}),
        ]
        with pytest.raises(KGPlanningError) as exc:
            KGQueryPlanner().validate_plan(steps, "客户「Jon V Yang」的订单")
        assert exc.value.code == "invalid_binding"


@pytest.mark.unit
class TestLlmFallback:
    def test_llm_plan_is_validated(self) -> None:
        proposal = KGPlanProposal(
            steps=[KGProposalStep(
                template_id="customer_orders",
                parameters={"customer_id": 11091},
                purpose="orders",
            )],
            confidence=0.8,
            reason="model",
        )
        planner = KGQueryPlanner(llm=_fake_llm(proposal))
        result = planner.plan("这个客户买了啥？客户 ID 11091")
        assert result.status == "planned"
        assert result.source == "llm"
        assert result.plan is not None
        assert result.plan.steps[0].template_id == "customer_orders"

    def test_llm_hallucinated_template_is_rejected(self) -> None:
        proposal = KGPlanProposal(
            steps=[KGProposalStep(template_id="made_up", parameters={})],
            confidence=0.9,
        )
        result = KGQueryPlanner(llm=_fake_llm(proposal)).plan("客户关系")
        assert result.status == "rejected"
        assert result.error_code == "unknown_template"

    def test_llm_cannot_invent_id(self) -> None:
        proposal = KGPlanProposal(
            steps=[KGProposalStep(
                template_id="customer_orders",
                parameters={"customer_id": 42},
            )],
            confidence=0.9,
        )
        result = KGQueryPlanner(llm=_fake_llm(proposal)).plan("这个客户买了什么？")
        assert result.status == "rejected"
        assert result.error_code == "fabricated_id"

    def test_llm_failure_returns_no_match(self) -> None:
        result = KGQueryPlanner(llm=_fake_llm(raises=True)).plan("客户关系")
        assert result.status == "no_match"
        assert result.source == "llm"

    def test_offline_planner_does_not_guess(self) -> None:
        result = KGQueryPlanner().plan("客户关系")
        assert result.status == "no_match"
        assert result.source == "none"


@pytest.mark.unit
class TestExtraction:
    def test_entity_ids_bind_to_kind(self) -> None:
        ids = extract_entity_ids("客户 ID 11091 的订单 43659 由供应商 ID 1 供货")
        assert ids["customer"] == [11091]
        assert ids["order"] == [43659]
        assert ids["supplier"] == [1]

    def test_id_marker_in_parentheses_uses_preceding_label(self) -> None:
        ids = extract_entity_ids("客户「Jon V Yang」（ID 11000）下过哪些订单？")
        assert ids["customer"] == [11000]

    def test_quoted_names_keep_kind(self) -> None:
        names = extract_quoted_names("供应商「Contoso」供应了哪些商品？")
        assert names == [("supplier", "Contoso")]
