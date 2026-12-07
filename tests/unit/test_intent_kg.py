"""Phase 0.6 intent tests: relationship_query + existing intent compatibility."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from src.core.state import make_state
from src.nodes.intent_understanding import (
    INTENTS,
    IntentUnderstandingNode,
    classify_by_rules,
    has_relationship_signal,
)


@pytest.mark.unit
class TestIntentVocabulary:
    def test_legacy_intents_preserved(self) -> None:
        assert set(INTENTS) >= {
            "data_query", "knowledge_query", "complex_analysis", "clarification",
        }

    def test_relationship_intent_added(self) -> None:
        assert "relationship_query" in INTENTS


@pytest.mark.unit
class TestRelationshipRules:
    @pytest.mark.parametrize(
        "question",
        [
            "客户 ID 11091 下过哪些订单？",
            "客户 ID 11091 的订单发货了哪些库存商品？",
            "客户 ID 11091 属于哪个客户类别？",
            "哪些客户购买过供应商 ID 1 供应的商品？",
            "供应商 ID 1 的送货城市在哪里？",
            "发票 43659 上的商品分别由哪些供应商提供？",
            "客户 ID 11091 与订单的关联路径",
            "请用图谱核对客户 11091 的订单",
        ],
    )
    def test_relationship_questions(self, question: str) -> None:
        result = classify_by_rules(question)
        assert result is not None
        assert result[0] == "relationship_query"

    @pytest.mark.parametrize(
        "question",
        [
            "统计客户订单数量",
            "统计最近三个月的销售额",
            "销售额最高的库存商品是哪一个？",
        ],
    )
    def test_plain_data_questions_stay_sql(self, question: str) -> None:
        result = classify_by_rules(question)
        assert result is not None
        assert result[0] == "data_query"

    @pytest.mark.parametrize(
        "question",
        [
            "报销政策是什么？",
            "供应链预警制度如何规定？",
        ],
    )
    def test_knowledge_questions_stay_rag(self, question: str) -> None:
        result = classify_by_rules(question)
        assert result is not None
        assert result[0] == "knowledge_query"

    def test_complex_with_relationship_is_still_complex(self) -> None:
        result = classify_by_rules("并结合制度说明客户 ID 11091 下过哪些订单")
        assert result is not None
        assert result[0] == "complex_analysis"

    def test_ambiguous_falls_through_to_llm_lane(self) -> None:
        assert classify_by_rules("帮我看看最近情况") is None


@pytest.mark.unit
class TestRelationshipSignal:
    @pytest.mark.parametrize(
        "question",
        [
            "客户 ID 1 下过哪些订单？",
            "供应商 ID 1 的客户有哪些？",
            "发票 1 上的商品由哪些供应商提供？",
            "订单与客户的关系",
            "多跳关联查询",
        ],
    )
    def test_positive(self, question: str) -> None:
        assert has_relationship_signal(question)

    @pytest.mark.parametrize(
        "question",
        [
            "统计客户订单数量",
            "供应链预警制度",
            "供应商 ID 1 的完整名称",
            "统计最近三个月销售额",
        ],
    )
    def test_negative(self, question: str) -> None:
        assert not has_relationship_signal(question)


@pytest.mark.unit
class TestNodeRuleLane:
    def test_relationship_rule_does_not_call_llm(self) -> None:
        llm = MagicMock()
        node = IntentUnderstandingNode(llm=llm)
        state = make_state("客户 ID 11091 下过哪些订单？")
        out = node.run(state)
        assert out["intent"] == "relationship_query"
        assert out["confidence"] >= 0.8
        llm.generate_structured.assert_not_called()

    def test_entities_include_typed_ids(self) -> None:
        node = IntentUnderstandingNode(llm=MagicMock())
        state = make_state("客户 ID 11091 下过哪些订单？")
        out = node.run(state)
        values = [item["value"] for item in out["entities"]]
        assert "id:客户:11091" in values
