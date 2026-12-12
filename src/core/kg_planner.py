"""KG template planner — natural language -> validated read-only KG plan.

Phase 0.6.  The planner is the missing *bridge* between a relationship
question and the fixed, read-only template catalogue in
:mod:`src.tools.kg_tool`.  It never generates Cypher: it only selects one of
the existing templates and binds its declared parameters.

Design (two lanes, mirroring intent / routing):

1. **Deterministic fast lane** — a small set of high-precision phrasings map
   straight to a template.  This keeps the common enterprise questions
   reproducible and offline-testable.
2. **Structured LLM fallback** — for phrasings the rules do not cover the
   model proposes a :class:`KGPlanProposal`; the proposal is then validated
   exactly like a rule plan.  Free-form Cypher is not expressible here.

Every plan is validated before it leaves this module:

- the template id must exist in the catalogue (``relationship_exists`` is a
  dynamic helper and is intentionally not selectable from natural language);
- every declared parameter must be present and non-empty;
- id parameters must be positive integers **and** must occur in the user
  question, bound to the right entity kind — a model cannot invent an id;
- name parameters must actually appear in the question;
- ``$from_step`` bindings may only reference an earlier ``find_*_by_name``
  step, which is how "look up the name, then traverse" stays bounded.

A rejected plan is returned as :class:`KGPlanningResult` (``status ==
"rejected"``) instead of being executed.  Execution is always performed by
the existing :class:`~src.tools.kg_tool.KGTool`.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.core.exceptions import LLMError
from src.core.llm_client import LLMClient
from src.core.prompt_safety import harden_system_prompt, wrap_user_input
from src.tools.kg_tool import KGTool

logger = logging.getLogger("eae.kg_planner")

# ``relationship_exists`` builds a statement from explicit labels at call
# time (``KGTool.query_relation_exists``); it has no plain
# ``template_id``/``parameters`` contract, so it cannot be selected from a
# natural-language question without inventing graph labels.  It stays
# available through its explicit API and is reported as a planner coverage
# gap rather than guessed.
_EXCLUDED_TEMPLATES: frozenset[str] = frozenset({"relationship_exists"})

# Canonical entity kind for each Chinese label used in questions.
_LABEL_ALIASES: dict[str, str] = {
    "客户类别": "buying_group",
    "客户组": "buying_group",
    "购买组": "buying_group",
    "库存商品": "stock_item",
    "商品": "stock_item",
    "产品": "stock_item",
    "客户": "customer",
    "供应商": "supplier",
    "订单": "order",
    "发票": "invoice",
}

# Which entity kind an id parameter is allowed to bind to.
_PARAM_KINDS: dict[str, frozenset[str]] = {
    "customer_id": frozenset({"customer"}),
    "supplier_id": frozenset({"supplier"}),
    "order_id": frozenset({"order"}),
    "invoice_id": frozenset({"invoice"}),
    "stock_item_id": frozenset({"stock_item"}),
    "item1_id": frozenset({"stock_item"}),
    "item2_id": frozenset({"stock_item"}),
    "buying_group_id": frozenset({"buying_group"}),
}

_LABEL_PATTERN = "|".join(sorted(_LABEL_ALIASES, key=len, reverse=True))
_LABEL_RE = re.compile(_LABEL_PATTERN)
# Label directly followed by an optional id marker and a number.
_DIRECT_ID_RE = re.compile(
    rf"({_LABEL_PATTERN})\s*(?:ID|id|编号|#)?\s*[:：]?\s*(\d+)"
)
# A bare ``ID 11000`` / ``编号 11000`` token.
_ID_MARKER_RE = re.compile(r"(?:ID|id|编号|#)\s*[:：]?\s*(\d+)")
_QUOTED_NAME_RE = re.compile(r"[「『\"“]([^」』\"”]{2,50})[」』\"”]")


class KGPlanningError(ValueError):
    """A proposed KG plan is invalid and must not be executed."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class KGPlanStep:
    """One read-only KG template invocation (no Cypher, only a template id)."""

    template_id: str
    parameters: dict[str, Any] = field(default_factory=dict)
    purpose: str = ""
    depends_on: list[int] = field(default_factory=list)


@dataclass
class KGPlan:
    """A validated, executable KG plan (one or two bounded steps)."""

    steps: list[KGPlanStep]
    confidence: float = 0.0
    source: Literal["rule", "llm"] = "rule"
    reason: str = ""


@dataclass
class KGPlanningResult:
    """Outcome of one planning attempt — never raises for a no-match."""

    plan: KGPlan | None
    status: Literal["planned", "no_match", "rejected"]
    source: Literal["rule", "llm", "none"]
    reason: str
    error_code: str = ""


# ---------------------------------------------------------------------------
# Structured LLM schema
# ---------------------------------------------------------------------------


class KGProposalStep(BaseModel):
    template_id: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)
    purpose: str = ""


class KGPlanProposal(BaseModel):
    """The model's *proposal*; validated by the planner before execution."""

    steps: list[KGProposalStep] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reason: str = ""


_SYSTEM_PROMPT = """你是企业知识图谱（Neo4j）查询规划器。
你只能从下面的只读模板目录中选择模板，绝不能生成 Cypher。

规则：
1. 只使用目录中存在的 template_id。
2. 只填写问题中真实出现的参数；问题里没有的参数不要猜测，留空。
3. ID 参数必须是正整数，且必须与正确实体匹配（customer_id 只能来自“客户”，
   supplier_id 只能来自“供应商”，order_id 只能来自“订单”，invoice_id 只能来自“发票”，
   stock_item_id 只能来自“商品/产品”）。
4. 如果问题要求的关系在目录中没有对应模板，返回空 steps，并说明“无匹配模板”。
5. 如果只知道实体名称、不知道 ID，可以先使用 find_customer_by_name /
   find_item_by_name / find_supplier_by_name，再在下一步用
   {{"$from_step": 1, "field": "customer_id"}} 绑定；不要编造 ID。
6. 最多两步。

返回 JSON: {{"steps": [{{"template_id": str, "parameters": {{...}}, "purpose": str}}],
             "confidence": 0~1, "reason": str}}"""


# ---------------------------------------------------------------------------
# Extraction helpers (shared by the rule lane and validation)
# ---------------------------------------------------------------------------


def extract_entity_ids(query: str) -> dict[str, list[int]]:
    """Extract entity ids tied to their Chinese entity label.

    Two passes so both ``客户 ID 11091`` and ``客户「Jon V Yang」（ID 11000）``
    resolve to the customer kind without accepting unrelated numbers.
    """
    found: dict[str, list[int]] = {}
    for match in _DIRECT_ID_RE.finditer(query):
        kind = _LABEL_ALIASES[match.group(1)]
        value = int(match.group(2))
        bucket = found.setdefault(kind, [])
        if value not in bucket:
            bucket.append(value)

    for match in _ID_MARKER_RE.finditer(query):
        value = int(match.group(1))
        if any(value in values for values in found.values()):
            continue
        prefix = query[: match.start()]
        last: str | None = None
        for label in _LABEL_RE.finditer(prefix):
            last = _LABEL_ALIASES[label.group(0)]
        if last is not None:
            bucket = found.setdefault(last, [])
            if value not in bucket:
                bucket.append(value)
    return found


def extract_quoted_names(query: str) -> list[tuple[str | None, str]]:
    """Return ``(kind, name)`` for every quoted entity name in *query*."""
    names: list[tuple[str | None, str]] = []
    for match in _QUOTED_NAME_RE.finditer(query):
        name = match.group(1).strip()
        if not name or name.isdigit():
            continue
        prefix = query[: match.start()]
        last: str | None = None
        for label in _LABEL_RE.finditer(prefix):
            last = _LABEL_ALIASES[label.group(0)]
        names.append((last, name))
    return names


def _first_id(ids: dict[str, list[int]], kind: str) -> int | None:
    values = ids.get(kind) or []
    return values[0] if values else None


def _first_name(names: list[tuple[str | None, str]], kind: str) -> str | None:
    for name_kind, name in names:
        if name_kind == kind:
            return name
    return None


def _coerce_positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------


class KGQueryPlanner:
    """Select and validate a read-only KG template plan for a question."""

    def __init__(self, llm: LLMClient | None = None) -> None:
        self._llm = llm
        self._catalog = self._load_catalog()

    # -- catalogue ----------------------------------------------------------

    @staticmethod
    def _load_catalog() -> dict[str, dict[str, Any]]:
        return {
            entry["id"]: entry
            for entry in KGTool.list_templates()
            if entry["id"] not in _EXCLUDED_TEMPLATES
        }

    def template_catalog(self) -> list[dict[str, Any]]:
        """The planner-visible templates (id / name / description / params)."""
        return list(self._catalog.values())

    def catalogue_status(self) -> dict[str, Any]:
        """Coverage summary used by tests and the Phase 0.6 report."""
        all_templates = {entry["id"] for entry in KGTool.list_templates()}
        return {
            "all": len(all_templates),
            "planner_visible": len(self._catalog),
            "excluded": sorted(all_templates - set(self._catalog)),
        }

    # -- public -------------------------------------------------------------

    def plan(self, query: str, *, entities: list[str] | None = None) -> KGPlanningResult:
        """Plan *query*; never execute anything.

        ``entities`` is the intent node's entity list (kept for traceability);
        the planner deliberately re-extracts ids from the question so a
        mis-parsed entity cannot silently become a template parameter.
        """
        del entities  # ids are validated against the raw question

        rule_steps: list[KGPlanStep] | None
        rule_reason: str
        try:
            rule_steps, rule_reason = self._plan_by_rules(query)
        except KGPlanningError as exc:
            logger.info(
                "kg plan rejected (rule): code=%s reason=%s query=%r",
                exc.code, exc.message, query,
            )
            return KGPlanningResult(
                plan=None, status="rejected", source="rule",
                reason=exc.message, error_code=exc.code,
            )
        if rule_steps is not None:
            try:
                plan = self.validate_plan(rule_steps, query)
            except KGPlanningError as exc:
                logger.info(
                    "kg plan rejected (rule): code=%s reason=%s query=%r",
                    exc.code, exc.message, query,
                )
                return KGPlanningResult(
                    plan=None, status="rejected", source="rule",
                    reason=f"{rule_reason}: {exc.message}", error_code=exc.code,
                )
            logger.info(
                "kg plan selected (rule): %s query=%r",
                [s.template_id for s in plan.steps], query,
            )
            return KGPlanningResult(
                plan=plan, status="planned", source="rule", reason=rule_reason,
            )

        if self._llm is None:
            return KGPlanningResult(
                plan=None, status="no_match", source="none",
                reason="no deterministic template matched",
            )

        proposal = self._propose_with_llm(query)
        if proposal is None:
            return KGPlanningResult(
                plan=None, status="no_match", source="llm",
                reason="model returned no KG template",
            )
        steps = [
            KGPlanStep(
                template_id=s.template_id,
                parameters=dict(s.parameters or {}),
                purpose=s.purpose,
            )
            for s in proposal.steps
        ]
        try:
            plan = self.validate_plan(steps, query)
        except KGPlanningError as exc:
            logger.info(
                "kg plan rejected (llm): code=%s reason=%s query=%r",
                exc.code, exc.message, query,
            )
            return KGPlanningResult(
                plan=None, status="rejected", source="llm",
                reason=f"model plan rejected: {exc.message}", error_code=exc.code,
            )
        plan.confidence = min(0.85, max(0.0, proposal.confidence))
        plan.source = "llm"
        plan.reason = proposal.reason or "model-proposed KG template"
        logger.info(
            "kg plan selected (llm): %s query=%r",
            [s.template_id for s in plan.steps], query,
        )
        return KGPlanningResult(
            plan=plan, status="planned", source="llm", reason=plan.reason,
        )

    # -- validation ---------------------------------------------------------

    def validate_plan(self, steps: list[KGPlanStep], query: str) -> KGPlan:
        """Validate a proposed plan; raises :class:`KGPlanningError` if unsafe."""
        if not steps:
            raise KGPlanningError("empty_plan", "KG plan has no steps")
        if len(steps) > 2:
            raise KGPlanningError("too_many_steps", "KG plan may contain at most two steps")

        ids = extract_entity_ids(query)
        names = [name for _kind, name in extract_quoted_names(query)]

        for index, step in enumerate(steps, start=1):
            spec = self._catalog.get(step.template_id)
            if spec is None:
                raise KGPlanningError(
                    "unknown_template",
                    f"template_id {step.template_id!r} is not planner-selectable; "
                    f"allowed: {sorted(self._catalog)}",
                )
            if not isinstance(step.parameters, dict):
                raise KGPlanningError(
                    "invalid_parameters", f"template {step.template_id!r} parameters must be a dict",
                )

            declared = list(spec["parameters"])
            allowed = set(declared)
            provided = set(step.parameters)
            extra = provided - allowed
            if extra:
                raise KGPlanningError(
                    "unknown_parameter",
                    f"template {step.template_id!r} has no parameter(s) {sorted(extra)}",
                )
            missing = [p for p in declared if step.parameters.get(p) in (None, "")]
            if missing:
                raise KGPlanningError(
                    "missing_parameter",
                    f"template {step.template_id!r} requires parameter(s) {missing}",
                )

            for param in declared:
                value = step.parameters[param]
                if isinstance(value, dict) and "$from_step" in value:
                    self._validate_binding(value, index, steps)
                    continue
                if param.endswith("_id"):
                    coerced = _coerce_positive_int(value)
                    if coerced is None:
                        raise KGPlanningError(
                            "invalid_parameter_type",
                            f"{param} must be a positive integer, got {value!r}",
                        )
                    step.parameters[param] = coerced
                    expected_kinds = _PARAM_KINDS.get(param, frozenset())
                    if expected_kinds:
                        allowed_ids: set[int] = set()
                        for kind in expected_kinds:
                            allowed_ids.update(ids.get(kind, []))
                        if not allowed_ids:
                            raise KGPlanningError(
                                "fabricated_id",
                                f"{param}={coerced} does not bind to any id mentioned in the question",
                            )
                        if coerced not in allowed_ids:
                            raise KGPlanningError(
                                "parameter_entity_mismatch",
                                f"{param}={coerced} does not match the entity kind(s) "
                                f"{sorted(expected_kinds)} mentioned in the question",
                            )
                elif param == "name":
                    name = str(value).strip()
                    if not name:
                        raise KGPlanningError("missing_parameter", "name must be non-empty")
                    if name not in query and not any(name in n or n in name for n in names):
                        raise KGPlanningError(
                            "fabricated_name",
                            f"name {name!r} does not appear in the question",
                        )
                    step.parameters[param] = name

            for dep in step.depends_on:
                if dep < 1 or dep >= index:
                    raise KGPlanningError(
                        "invalid_dependency",
                        f"step {index} depends_on {dep}, which is not an earlier step",
                    )

        return KGPlan(steps=steps, confidence=0.9, source="rule", reason="validated rule plan")

    @staticmethod
    def _validate_binding(value: dict[str, Any], index: int, steps: list[KGPlanStep]) -> None:
        raw_step = value.get("$from_step")
        field_name = str(value.get("field") or "")
        try:
            source_step = int(raw_step)
        except (TypeError, ValueError) as exc:
            raise KGPlanningError(
                "invalid_binding", f"$from_step must be an integer, got {raw_step!r}",
            ) from exc
        if source_step < 1 or source_step >= index:
            raise KGPlanningError(
                "invalid_binding",
                f"step {index} binding references {source_step}, which is not an earlier step",
            )
        if not field_name:
            raise KGPlanningError("invalid_binding", "$from_step binding requires a field name")
        upstream = steps[source_step - 1].template_id
        if not (upstream.startswith("find_") and upstream.endswith("_by_name")):
            raise KGPlanningError(
                "invalid_binding",
                f"$from_step may only bind to a find_*_by_name step, got {upstream!r}",
            )

    # -- deterministic fast lane -------------------------------------------

    def _plan_by_rules(self, query: str) -> tuple[list[KGPlanStep] | None, str]:
        q = query
        ids = extract_entity_ids(q)
        names = extract_quoted_names(q)

        def single(template: str, params: dict[str, Any], purpose: str) -> list[KGPlanStep]:
            return [KGPlanStep(template_id=template, parameters=params, purpose=purpose)]

        def customer_target(
            template: str, extra: dict[str, Any], purpose: str,
        ) -> list[KGPlanStep]:
            customer_id = _first_id(ids, "customer")
            if customer_id is not None:
                return single(template, {"customer_id": customer_id, **extra}, purpose)
            customer_name = _first_name(names, "customer")
            if customer_name is not None:
                return [
                    KGPlanStep(
                        template_id="find_customer_by_name",
                        parameters={"name": customer_name},
                        purpose="resolve customer name to id",
                    ),
                    KGPlanStep(
                        template_id=template,
                        parameters={
                            "customer_id": {"$from_step": 1, "field": "customer_id"},
                            **extra,
                        },
                        purpose=purpose,
                        depends_on=[1],
                    ),
                ]
            return single(template, dict(extra), purpose)

        def supplier_target(
            template: str, extra: dict[str, Any], purpose: str,
        ) -> list[KGPlanStep]:
            supplier_id = _first_id(ids, "supplier")
            if supplier_id is not None:
                return single(template, {"supplier_id": supplier_id, **extra}, purpose)
            supplier_name = _first_name(names, "supplier")
            if supplier_name is not None:
                return [
                    KGPlanStep(
                        template_id="find_supplier_by_name",
                        parameters={"name": supplier_name},
                        purpose="resolve supplier name to id",
                    ),
                    KGPlanStep(
                        template_id=template,
                        parameters={
                            "supplier_id": {"$from_step": 1, "field": "supplier_id"},
                            **extra,
                        },
                        purpose=purpose,
                        depends_on=[1],
                    ),
                ]
            return single(template, dict(extra), purpose)

        # 0. Known template-coverage gaps: record them explicitly instead of
        #    selecting a template that cannot answer the direction.
        if re.search(
            r"订单.{0,24}(?:属于哪个|哪个客户|的客户|客户是谁|归属)",
            q,
        ):
            raise KGPlanningError(
                "unsupported_relationship",
                "no read-only template for Order -> Customer (reverse PLACED traversal)",
            )
        if (
            "供应商" in q
            and not re.search(r"客户.{0,24}供应商", q)
            and re.search(
                r"供应商.{0,24}(?:供应|提供|供货).{0,16}(?:产品|商品|库存商品|物料)"
                r"|供应商.{0,12}(?:产品|商品)",
                q,
            )
        ):
            raise KGPlanningError(
                "unsupported_relationship",
                "no read-only template for Supplier -> Product (reverse SUPPLIED_BY traversal)",
            )

        # 1. Invoice relations (most specific first).
        if "发票" in q:
            invoice_id = _first_id(ids, "invoice")
            base = {"invoice_id": invoice_id} if invoice_id is not None else {}
            if "供应商" in q or "供货" in q:
                return single("invoice_item_suppliers", base, "invoice -> item -> supplier"), "invoice supplier traversal"
            if any(word in q for word in ("商品", "产品", "库存商品", "行项目")):
                return single("invoice_lines", base, "invoice -> shipped items"), "invoice item traversal"

        # 2. Supplier -> city.
        if "供应商" in q and any(word in q for word in ("城市", "州", "省", "送货")):
            return supplier_target("supplier_city", {}, "supplier -> delivery city"), "supplier city traversal"

        # 3. Customer + supplier combinations.
        customer_id = _first_id(ids, "customer")
        supplier_id = _first_id(ids, "supplier")
        if customer_id is not None and supplier_id is not None and any(
            word in q for word in ("商品", "产品", "库存商品")
        ):
            return (
                single(
                    "customer_items_via_supplier",
                    {"customer_id": customer_id, "supplier_id": supplier_id},
                    "customer -> order -> item -> supplier",
                ),
                "customer/supplier item intersection traversal",
            )
        if customer_id is not None and "供应商" in q:
            return customer_target(
                "customer_item_suppliers", {}, "customer -> item -> supplier",
            ), "customer item supplier traversal"

        # 4. Who bought from a supplier (must precede generic customer rules).
        buyer_pattern = re.search(
            r"(?:哪些|多少|什么)?客户.{0,24}(?:购买|买|订购|采购|下过).{0,24}供应商"
            r"|供应商.{0,24}(?:哪些|多少|什么)?客户",
            q,
        )
        if buyer_pattern and "供应商" in q:
            return supplier_target(
                "supplier_customers", {}, "supplier -> item -> invoice -> order -> customer",
            ), "supplier customer traversal"

        # 5. Customer relations.
        if "客户" in q:
            if any(word in q for word in ("类别", "客户组", "购买组", "属于哪个", "属于哪一")):
                return customer_target(
                    "customer_buying_group", {}, "customer -> buying group",
                ), "customer buying group traversal"
            if "订单" in q and any(
                word in q for word in ("商品", "产品", "库存商品", "发货")
            ):
                return customer_target(
                    "customer_order_item_paths", {}, "customer -> order -> item",
                ), "customer order item traversal"
            if "订单" in q and any(
                word in q for word in ("数量", "多少个", "多少笔", "几笔", "计数")
            ):
                return customer_target(
                    "count_orders_by_customer", {}, "count a customer's orders",
                ), "customer order count"
            if "发票" in q:
                return customer_target(
                    "customer_invoices", {}, "customer -> order -> invoice",
                ), "customer invoice traversal"
            if "订单" in q or "下过" in q:
                return customer_target(
                    "customer_orders", {}, "customer -> orders",
                ), "customer order traversal"

        # 6. Order relations.
        if "订单" in q:
            order_id = _first_id(ids, "order")
            base = {"order_id": order_id} if order_id is not None else {}
            if any(word in q for word in ("商品", "产品", "库存商品", "行项目", "包含", "包括")):
                return single("order_items", base, "order -> stock items"), "order item traversal"
            if "发票" in q:
                return single("order_invoices", base, "order -> invoices"), "order invoice traversal"

        # 7. Item -> supplier.  A supplier->item question also hits this
        #    branch; validation then rejects it for a missing stock_item_id,
        #    which is the honest "no template for this direction" outcome.
        if any(word in q for word in ("商品", "产品", "库存商品")) and any(
            word in q for word in ("供应商", "供货", "提供")
        ):
            item_id = _first_id(ids, "stock_item")
            if item_id is not None:
                return (
                    single("item_suppliers", {"stock_item_id": item_id}, "item -> supplier"),
                    "item supplier traversal",
                )
            item_name = _first_name(names, "stock_item")
            if item_name is not None:
                return [
                    KGPlanStep(
                        template_id="find_item_by_name",
                        parameters={"name": item_name},
                        purpose="resolve item name to id",
                    ),
                    KGPlanStep(
                        template_id="item_suppliers",
                        parameters={"stock_item_id": {"$from_step": 1, "field": "stock_item_id"}},
                        purpose="item -> supplier",
                        depends_on=[1],
                    ),
                ], "item supplier traversal by name"
            # e.g. "供应商 ID 1 供应了哪些产品": the reverse direction has no
            # template.  Return the intended template with the missing
            # required parameter so validation rejects it honestly.
            return single("item_suppliers", {}, "item -> supplier"), "item supplier traversal"

        # 8. Entity lookup by id (name / details questions).
        lookup_terms = ("名称", "名字", "是什么", "详细信息", "资料", "信息")
        if any(term in q for term in lookup_terms):
            for kind, template in (
                ("customer", "customer_by_id"),
                ("supplier", "supplier_by_id"),
                ("stock_item", "item_by_id"),
                ("order", "order_by_id"),
                ("invoice", "invoice_by_id"),
            ):
                entity_id = _first_id(ids, kind)
                if entity_id is None:
                    continue
                param = {
                    "customer": "customer_id",
                    "supplier": "supplier_id",
                    "stock_item": "stock_item_id",
                    "order": "order_id",
                    "invoice": "invoice_id",
                }[kind]
                return single(template, {param: entity_id}, f"{kind} lookup by id"), "entity lookup by id"

        # 9. Name-only two-step plans (no id in the question).
        customer_name = _first_name(names, "customer")
        if customer_name is not None and "客户" in q:
            if any(word in q for word in ("类别", "客户组", "购买组", "属于哪个")):
                return customer_target(
                    "customer_buying_group", {}, "customer -> buying group",
                ), "customer buying group by name"
            if "订单" in q and any(
                word in q for word in ("商品", "产品", "库存商品", "发货")
            ):
                return customer_target(
                    "customer_order_item_paths", {}, "customer -> order -> item",
                ), "customer order item by name"
            if "订单" in q or "下过" in q:
                return customer_target(
                    "customer_orders", {}, "customer -> orders",
                ), "customer order by name"

        if _first_name(names, "supplier") is not None:
            if "城市" in q or "州" in q or "省" in q:
                # ``supplier_target`` reads the same quoted name.
                return supplier_target(
                    "supplier_city", {}, "supplier -> delivery city",
                ), "supplier city by name"
            if "客户" in q:
                return supplier_target(
                    "supplier_customers", {}, "supplier -> customers",
                ), "supplier customer by name"

        item_name = _first_name(names, "stock_item")
        if item_name is not None and any(word in q for word in ("供应商", "供货", "提供")):
            return [
                KGPlanStep(
                    template_id="find_item_by_name",
                    parameters={"name": item_name},
                    purpose="resolve item name to id",
                ),
                KGPlanStep(
                    template_id="item_suppliers",
                    parameters={"stock_item_id": {"$from_step": 1, "field": "stock_item_id"}},
                    purpose="item -> supplier",
                    depends_on=[1],
                ),
            ], "item supplier by name"

        return None, "no deterministic template matched"

    # -- LLM lane -----------------------------------------------------------

    def _propose_with_llm(self, query: str) -> KGPlanProposal | None:
        if self._llm is None:
            return None
        catalog_lines = [
            f"- {entry['id']} | params={entry['parameters']} | {entry['description']}"
            for entry in self._catalog.values()
        ]
        user = (
            "可用模板目录:\n" + "\n".join(catalog_lines)
            + f"\n\n用户问题:\n{wrap_user_input(query, label='QUESTION')}"
        )
        try:
            proposal = self._llm.generate_structured(
                harden_system_prompt(_SYSTEM_PROMPT), user, KGPlanProposal,
            )
        except LLMError as exc:
            logger.info("kg planner LLM failed: %s", exc.message)
            return None
        except Exception as exc:  # noqa: BLE001 - malformed structured output
            logger.info("kg planner LLM returned malformed output: %s", exc)
            return None
        if not proposal.steps:
            return None
        return proposal


__all__ = [
    "KGPlan",
    "KGPlanProposal",
    "KGPlanStep",
    "KGPlanningError",
    "KGPlanningResult",
    "KGQueryPlanner",
    "extract_entity_ids",
    "extract_quoted_names",
]
