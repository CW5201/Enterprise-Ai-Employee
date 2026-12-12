"""Node: Intent Understanding — classify the user query into a typed intent.

Two lanes (docs/ROADMAP.md Phase 1):

1. **Rule fast lane** — deterministic keyword signals decide
   ``data_query`` / ``knowledge_query`` / ``complex_analysis`` immediately
   (cheap, fast, no model call).  Ambiguous queries fall through to the LLM.
2. **LLM lane** — :class:`IntentResult` is requested through the unified
   LLM client and validated by Pydantic; free-text model output can never
   reach downstream nodes unstructured.

Outputs written to AgentState: ``intent``, ``confidence``, ``entities``,
``plan`` (the intent-level interpretation).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator

from src.core.exceptions import LLMError
from src.core.llm_client import LLMClient
from src.core.observability import observe
from src.core.prompt_safety import harden_system_prompt, wrap_user_input
from src.core.state import AgentState, ErrorRecord

# ---------------------------------------------------------------------------
# Structured schema
# ---------------------------------------------------------------------------

IntentLabel = Literal[
    "data_query",
    "knowledge_query",
    "relationship_query",
    "complex_analysis",
    "clarification",
]

INTENTS: tuple[str, ...] = (
    "data_query",
    "knowledge_query",
    "relationship_query",
    "complex_analysis",
    "clarification",
)


class IntentResult(BaseModel):
    """Pydantic schema for the intent LLM call — output is always validated."""

    intent: IntentLabel
    confidence: float = Field(ge=0.0, le=1.0)
    entities: list[str] = Field(default_factory=list)
    reason: str = ""

    @field_validator("intent")
    @classmethod
    def _check_intent(cls, value: str) -> str:
        if value not in INTENTS:
            raise ValueError(f"intent {value!r} is not in the Phase 1 taxonomy {INTENTS}")
        return value


# ---------------------------------------------------------------------------
# Ambiguity register
# ---------------------------------------------------------------------------

_AMBIGUITY_REGISTER_PATH = Path(__file__).resolve().parent.parent.parent / "config" / "ambiguity_register.yaml"
_AMBIGUITY_REGISTER: list[str] = []


def _load_ambiguity_register() -> list[str]:
    """Load ambiguity patterns from config/ambiguity_register.yaml."""
    global _AMBIGUITY_REGISTER
    if not _AMBIGUITY_REGISTER:
        try:
            if _AMBIGUITY_REGISTER_PATH.exists():
                with _AMBIGUITY_REGISTER_PATH.open(encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                # Expect a list under key 'patterns' or the whole file is a list
                if isinstance(data, dict) and "patterns" in data:
                    _AMBIGUITY_REGISTER = [str(p).lower() for p in data["patterns"]]
                elif isinstance(data, list):
                    _AMBIGUITY_REGISTER = [str(p).lower() for p in data]
                else:
                    _AMBIGUITY_REGISTER = []
            else:
                _AMBIGUITY_REGISTER = []
        except Exception:
            _AMBIGUITY_REGISTER = []
    return _AMBIGUITY_REGISTER


# ---------------------------------------------------------------------------
# Rule fast lane
# ---------------------------------------------------------------------------

_DATA_KEYWORDS = [
    "查询", "统计", "多少", "数量", "金额", "总额", "订单", "销售额", "营收",
    "利润", "客户", "产品", "库存", "前10", "top", "排名", "合计", "平均",
    "占比", "趋势", "环比", "同比", "最大", "最少", "最多",
]
_KNOWLEDGE_KEYWORDS = [
    "政策", "制度", "规定", "标准", "报销", "流程", "手册", "规范",
    "要求", "说明", "是什么", "什么意思", "怎么", "如何",
]
_COMPLEX_MARKERS = [
    "并结合", "以及", "综合", "同时", "交叉", "对比", "结合相关", "解释结果",
]

# High-precision relationship signals (Phase 0.6).
#
# These patterns describe *entity traversal*, not merely entity mentions.
# A bare "客户" / "订单" / "供应链" must NOT turn a statistics or policy
# question into a KG query: "统计客户订单数量", "供应商 ID 1 的完整名称" and
# "供应链预警制度" all stay on their existing SQL/RAG lanes.  Each pattern
# below requires two entities or an explicit relational verb.
_RELATIONSHIP_PATTERNS: tuple[str, ...] = (
    r"下过(?:哪些|什么)订单",
    r"有哪些订单",
    r"订单(?:编号|列表)",
    r"订单.{0,12}(?:包含|包括|发货了?|关联)(?:哪些|什么)?\s*(?:库存)?(?:商品|产品)",
    r"发票.{0,16}(?:哪些|什么)?\s*供应商",
    r"发票.{0,16}(?:商品|产品|行项目)",
    r"客户.{0,12}(?:发票|供应商)",
    r"(?:哪些)?客户.{0,8}(?:购买|买).{0,8}供应商",
    r"供应商.{0,12}(?:客户|送货城市|城市)",
    r"(?:商品|库存商品|产品).{0,12}(?:供应商|供货)",
    r"供应商.{0,16}(?:供应|提供|供货).{0,12}(?:产品|商品|库存商品|物料)",
    r"订单.{0,12}(?:发票)",
    r"订单.{0,16}(?:属于哪个|哪个客户|归属)",
    r"(?:客户|供应商|订单|发票|库存商品|商品|产品)\s*(?:ID|id|编号)?\s*\d+"
    r"\s*的\s*(?:名称|名字|详细信息|资料|信息)\s*(?:是什么|是啥|是多少|叫什么)",
    r"(?:属于哪个|属于哪一).{0,12}(?:类别|组)",
    r"(?:订单|客户|产品|供应商)关联",
    r"关联路径",
    r"图谱核对|用图谱|图谱查询",
    r"上下游|多跳",
    r"(?:客户|订单|供应商|发票|商品|库存商品|产品).{0,6}(?:与|和|跟)"
    r".{0,8}(?:客户|订单|供应商|发票|商品|库存商品|产品).{0,6}(?:关系|关联|路径)",
)
_RELATIONSHIP_RE = re.compile("|".join(f"(?:{p})" for p in _RELATIONSHIP_PATTERNS))

# Entity + numeric id mentions, kept as intent entities for routing traces.
_ID_ENTITY_RE = re.compile(
    r"(客户|供应商|订单|发票|库存商品|商品)\s*(?:ID|id|编号)?\s*([0-9]+)"
)


def _contains_any(text: str, keywords: list[str]) -> bool:
    return any(k in text.lower() for k in keywords)


def has_relationship_signal(query: str) -> bool:
    """True when *query* asks for an entity relationship / traversal.

    Deliberately narrow: the rule lane only fires on phrasings that map to a
    real KG traversal.  Everything else falls through to the LLM lane (or the
    existing data / knowledge rules), so plain statistics never become KG.
    """
    return bool(_RELATIONSHIP_RE.search(query))


def _extract_data_entities(query: str) -> list[str]:
    entities: list[str] = []
    top_match = re.search(r"前\s*(\d+)", query)
    if top_match:
        entities.append(f"top_n:{top_match.group(1)}")
    for name in re.findall(r"['‘’]([^’‘']{1,40})['‘’]", query):
        entities.append(name)
    for label, value in _ID_ENTITY_RE.findall(query):
        entities.append(f"id:{label}:{value}")
    return entities


def classify_by_rules(query: str) -> tuple[str, float, list[str], str] | None:
    """Return (intent, confidence, entities, reason) when a rule is decisive.

    A rule fires only when the signal is strong enough to skip the LLM:
    - ambiguity patterns present    -> clarification
    - complex markers + data terms  -> complex_analysis
    - a traversal phrasing          -> relationship_query
    - data terms only               -> data_query
    - policy terms only             -> knowledge_query
    Anything ambiguous returns None (LLM lane).

    The ambiguity register is checked FIRST and deliberately so: an undefined
    business term (``config/ambiguity_register.yaml``) must be clarified even
    when the phrasing otherwise looks like a data question.  The register is
    therefore only allowed to contain phrasings with no defined 口径 — a
    decisive metric term such as "订单数量" belongs in ``_DATA_KEYWORDS``,
    never in the register (see tests/unit/test_intent_ambiguity.py).
    """
    # Ambiguity register first: an undefined 口径 outranks a data/knowledge hit.
    ambiguity_patterns = _load_ambiguity_register()
    if any(pattern in query.lower() for pattern in ambiguity_patterns):
        return "clarification", 0.95, [], "rule: ambiguity pattern detected"

    has_complex = _contains_any(query, _COMPLEX_MARKERS)
    has_data = _contains_any(query, _DATA_KEYWORDS)
    has_knowledge = _contains_any(query, _KNOWLEDGE_KEYWORDS)
    has_relationship = has_relationship_signal(query)

    if has_complex and has_data:
        return "complex_analysis", 0.95, _extract_data_entities(query), "rule: 数据查询 + 结合文档解释"
    if has_relationship:
        return (
            "relationship_query",
            0.9,
            _extract_data_entities(query),
            "rule: 实体关系/图谱遍历问法",
        )
    if has_data and not has_knowledge:
        return "data_query", 0.95, _extract_data_entities(query), "rule: 数据查询关键词"
    if has_knowledge and not has_data:
        return "knowledge_query", 0.95, [], "rule: 政策/制度/文档关键词"
    return None


# ---------------------------------------------------------------------------
# LLM lane
# ---------------------------------------------------------------------------

_SYSTEM_PROMPT = """你是企业 AI 数字员工的意图理解模块。
将用户问题分类到以下意图之一，并抽取关键实体：
- data_query: 针对结构化业务数据的查询/统计（订单、金额、客户、库存…）
- knowledge_query: 企业制度、政策、流程、规范类文档问答
- relationship_query: 实体关系/图谱遍历（客户-订单、订单-商品、商品-供应商、多跳关系、上下游）
- complex_analysis: 需要同时使用数据查询和业务文档解释的复合任务
- clarification: 问题模糊、缺关键信息或超出企业任务范围

返回 JSON: {{"intent": str, "confidence": 0~1, "entities": [str], "reason": str}}
意图必须是上述五个取值之一，不得返回其他值。
普通统计/排名问题即使提到客户、订单等实体，也应归为 data_query；只有确实要求
沿实体关系查询时才归为 relationship_query。"""


def _llm_classify(query: str, llm: LLMClient) -> IntentResult:
    return llm.generate_structured(
        harden_system_prompt(_SYSTEM_PROMPT),
        f"用户问题:\n{wrap_user_input(query, label='QUESTION')}",
        IntentResult,
    )


# ---------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------

class IntentUnderstandingNode:
    """Intent node: rule fast lane first, LLM lane for ambiguous queries."""

    def __init__(self, llm: LLMClient | None = None) -> None:
        self._llm = llm or LLMClient()

    @observe("intent")
    def run(self, state: AgentState) -> AgentState:
        query = state.get("user_query", "")
        errors: list[ErrorRecord] = []
        entities: list[dict[str, Any]] = []

        rule = classify_by_rules(query)
        if rule is not None:
            intent, confidence, raw_entities, reason = rule
        else:
            try:
                parsed = _llm_classify(query, self._llm)
                intent, confidence = parsed.intent, parsed.confidence
                raw_entities, reason = parsed.entities, parsed.reason
            except LLMError as exc:
                errors.append(ErrorRecord(stage="intent", message=str(exc.message)))
                intent, confidence, raw_entities, reason = "clarification", 0.0, [], f"LLM 不可用: {exc.message}"

        entities = [{"type": "raw", "value": e} for e in raw_entities]
        return {
            "intent": intent,
            "confidence": confidence,
            "entities": entities,
            "plan": f"intent={intent} ({reason})",
            "errors": errors,
        }


__all__ = [
    "IntentResult",
    "INTENTS",
    "IntentUnderstandingNode",
    "classify_by_rules",
    "has_relationship_signal",
]
