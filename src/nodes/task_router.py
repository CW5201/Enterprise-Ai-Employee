"""Node: Task-Adaptive Dynamic Router (Phase 3).

Pipeline (Innovation 1, RQ1)::

    user query + intent
        │
        ▼
    LLM structured TaskProfile  (capability flags + ambiguity + difficulty)
        │
        ▼
    capability extraction      (TaskProfile.capability_vector)
        │
        ▼
    candidate tools            (config/routing_rules.yaml capability_rules)
        │
        ▼
    routing rules + guardrails (single vs multi_tool vs clarification)
        │
        ▼
    RoutingDecision.model_validate  (strict — malformed output rejected)

Two lanes (mirrors Phase 1 intent node):

1. **Rule lane** — when the Phase 1 intent is unambiguous and its
   capability mapping is decisive, build the TaskProfile deterministically
   (no LLM call, cheap, fast, fully reproducible baseline-C behaviour).
2. **LLM lane** — ambiguous intents request a structured TaskProfile from
   the model.  The model output is *proposed*, not trusted: it is
   Pydantic-validated and re-checked by the rule engine; an unknown tool
   or route raises :class:`RoutingDecisionError` rather than silently
   falling back to RAG.

The node writes the structured decision and a full audit trace to
AgentState: ``routing_decision``, ``routing_trace`` (task profile,
candidates, selected tools, reason, timestamp, latency — never secrets).
"""

from __future__ import annotations

import logging
import time
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.core.exceptions import LLMError
from src.core.kg_planner import KGPlan, KGPlanningResult, KGQueryPlanner
from src.core.llm_client import LLMClient
from src.core.observability import observe
from src.core.prompt_safety import harden_system_prompt, wrap_user_input
from src.core.routing_rules import RoutingPolicy, generate_candidates
from src.core.routing_rules import decide as _decide_rule
from src.core.routing_types import ExecutionStep, RoutingDecision, TaskProfile
from src.core.state import AgentState, ErrorRecord
from src.nodes.intent_understanding import has_relationship_signal

logger = logging.getLogger("eae.task_router")


class RoutingDecisionError(Exception):
    """Raised when a proposed routing decision fails validation.

    No silent fallback: the caller (graph / orchestrator) records the
    error and routes to clarification.
    """

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}


# ---------------------------------------------------------------------------
# Structured LLM schema — the model proposes a TaskProfile, not free text
# ---------------------------------------------------------------------------


class TaskProfileProposal(BaseModel):
    """The LLM's structured proposal for a task's capability profile."""

    task_type: Literal[
        "knowledge_lookup", "structured_lookup", "aggregation",
        "relationship_query", "statistical_analysis", "trend_analysis",
        "comparison", "report_generation", "multi_source_analysis",
        "ambiguous_task",
    ] = "ambiguous_task"
    requires_structured_data: bool = False
    requires_unstructured_knowledge: bool = False
    requires_relationship_reasoning: bool = False
    requires_statistical_analysis: bool = False
    requires_visualization: bool = False
    requires_multi_source: bool = False
    ambiguity: float = Field(default=0.0, ge=0.0, le=1.0)
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    reason: str = ""

    def to_task_profile(self, task_id: str) -> TaskProfile:
        return TaskProfile(
            task_id=task_id,
            task_type=self.task_type,  # type: ignore[arg-type]
            requires_structured_data=self.requires_structured_data,
            requires_unstructured_knowledge=self.requires_unstructured_knowledge,
            requires_relationship_reasoning=self.requires_relationship_reasoning,
            requires_statistical_analysis=self.requires_statistical_analysis,
            requires_visualization=self.requires_visualization,
            requires_multi_source=self.requires_multi_source,
            ambiguity=self.ambiguity,
            difficulty=self.difficulty,
        )


_TASK_PROFILE_SYSTEM = """你是企业 AI 数字员工的任务特征分析模块。
把用户任务转成结构化的 TaskProfile（能力需求标志 + 歧义度 + 难度）。
判断标准：
- requires_structured_data: 需要精确业务数据/统计（订单、金额、数量、排名…）
- requires_unstructured_knowledge: 需要政策/制度/流程/规范等文档知识
- requires_relationship_reasoning: 需要实体关系或多跳（客户-订单-商品-供应商、组织汇报）
- requires_statistical_analysis: 需要计算派生指标（增长率、占比、均值、趋势）
- requires_visualization: 明确要求图表/可视化
- requires_multi_source: 真正需要 ≥2 类知识源协同
- ambiguity: 0~1，关键信息缺失越多越高；"最近/大概/帮我看看"这类模糊措辞提高
- difficulty: easy / medium / hard
返回 JSON: {{"task_type": str, "requires_structured_data": bool, ... , "ambiguity": 0~1, "difficulty": str, "reason": str}}"""


# Intent -> deterministic capability flags (rule lane).
# Only unambiguous Phase 1 intents map directly; everything else goes LLM.
_RULE_LANE: dict[str, dict[str, Any]] = {
    "knowledge_query": {"task_type": "knowledge_lookup", "requires_unstructured_knowledge": True},
    "data_query": {"task_type": "structured_lookup", "requires_structured_data": True},
    "relationship_query": {
        "task_type": "relationship_query",
        "requires_relationship_reasoning": True,
    },
    "complex_analysis": {
        "task_type": "multi_source_analysis",
        "requires_structured_data": True,
        "requires_unstructured_knowledge": True,
        "requires_statistical_analysis": True,
        "requires_multi_source": True,
    },
    # The Phase 1 intent node returns ``clarification`` from its rule fast lane
    # for registered ambiguous phrasings (config/ambiguity_register.yaml).
    # That verdict is decisive and must reach the router unchanged: without
    # this entry the intent would fall through to the LLM lane and a live
    # model could "rescue" a question the ambiguity register says must be
    # clarified.  ambiguity=1.0 makes the rule engine route to clarification.
    "clarification": {"task_type": "ambiguous_task", "ambiguity": 1.0},
}


_KNOWLEDGE_HINTS = (
    "制度", "政策", "规定", "流程", "规范", "文档", "手册", "标准",
)
_DATA_ANALYSIS_HINTS = (
    "销售额", "营收", "利润", "金额", "平均", "增长率", "占比", "排名",
    "趋势", "统计", "汇总", "合计", "总额",
)


class TaskRouterNode:
    """Dynamic Task-Adaptive Router (replaces Phase 1 SupervisorRouterNode
    when constructed via ``build_graph(phase3=True)``)."""

    def __init__(
        self,
        llm: LLMClient | None = None,
        policy: RoutingPolicy | None = None,
        min_confidence: float | None = None,
        kg_planner: KGQueryPlanner | None = None,
    ) -> None:
        self._llm = llm or LLMClient()
        self._policy = policy or RoutingPolicy.load()
        self._kg_planner = kg_planner or KGQueryPlanner(llm=self._llm)
        self._min_confidence = (
            min_confidence if min_confidence is not None
            else float(self._policy.__dict__.get("clarification_max_ambiguity", 0.6))
        )

    # -- public -------------------------------------------------------------

    @observe("routing")
    def run(self, state: AgentState) -> AgentState:
        t0 = time.perf_counter()
        query = state.get("user_query", "")
        intent = str(state.get("intent") or "")
        intent_conf = float(state.get("confidence") or 0.0)
        task_id = str(state.get("request_id") or "task")
        errors: list[ErrorRecord] = []

        # 1. Task profile: rule lane first, LLM lane for the rest.
        profile = self._build_profile(task_id, query, intent, intent_conf, errors)
        profile = self._augment_relationship_profile(profile, query, intent)

        # 2. Candidates + decision (rule engine; validated models only).
        candidates = generate_candidates(profile, self._policy)
        try:
            decision = self._decide(profile, errors)
        except RoutingDecisionError:
            # Rejected decision: route to clarification explicitly.  No
            # silent fallback to RAG — the trace records the rejection.
            decision = _clarification_decision(
                "routing decision rejected by validation -> clarification",
                confidence=0.0,
            )

        # 2b. KG template planning (Phase 0.6).  A relationship decision only
        #     becomes executable once a template + bound parameters exist.
        decision, kg_audit = self._apply_kg_planning(
            query, intent, intent_conf, profile, decision, errors,
        )

        # 3. Confidence gate: a low-confidence *non-clarification* decision
        #    must be demoted to clarification — no silent guessing.
        if decision.route_type != "clarification" and decision.confidence < self._min_confidence:
            decision = _clarification_decision(
                f"low routing confidence {decision.confidence:.2f} < {self._min_confidence}",
                confidence=decision.confidence,
            )
            errors.append(ErrorRecord(
                stage="routing", message="confidence gate -> clarification",
                details={"confidence": decision.confidence},
            ))

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        trace = {
            "task_profile": profile.model_dump(),
            "candidates": [
                {"tool": c.tool, "weight": c.weight, "reason": c.reason} for c in candidates
            ],
            "selected_tools": list(decision.tools),
            "route_type": decision.route_type,
            "reason": decision.reason,
            "confidence": decision.confidence,
            "kg_plans": [kg_audit] if kg_audit else [],
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "latency_ms": latency_ms,
        }
        if kg_audit is not None:
            logger.info(
                "routing kg audit: status=%s source=%s route=%s reason=%s",
                kg_audit.get("status"), kg_audit.get("source"),
                decision.route_type, kg_audit.get("reason"),
            )

        return {
            "route": decision.route_type,
            "route_confidence": decision.confidence,
            "plan": _plan_to_text(decision),
            "routing_decision": decision.model_dump(),
            "routing_trace": trace,
            "tools_selected": list(decision.tools),
            "errors": errors,
        }

    # -- lanes --------------------------------------------------------------

    def _build_profile(
        self,
        task_id: str,
        query: str,
        intent: str,
        intent_conf: float,
        errors: list[ErrorRecord],
    ) -> TaskProfile:
        if intent in _RULE_LANE and intent_conf >= 0.8:
            flags: dict[str, Any] = {"task_id": task_id, **_RULE_LANE[intent]}
            return TaskProfile(**flags)

        try:
            proposal: TaskProfileProposal = self._llm.generate_structured(
                harden_system_prompt(_TASK_PROFILE_SYSTEM),
                (
                    f"用户任务:\n{wrap_user_input(query, label='TASK')}\n"
                    f"已识别意图: {intent or 'unknown'}"
                ),
                TaskProfileProposal,
            )
            return proposal.to_task_profile(task_id)
        except LLMError as exc:
            errors.append(ErrorRecord(stage="routing", message=f"task profile LLM failed: {exc.message}"))
            # Honest degradation: mark the task ambiguous — the rule engine
            # will route to clarification.  NEVER guess a capability set.
            return TaskProfile(task_id=task_id, task_type="ambiguous_task", ambiguity=1.0)
        except Exception as exc:  # noqa: BLE001 — malformed structured output
            errors.append(ErrorRecord(stage="routing", message=f"task profile malformed: {exc}"))
            return TaskProfile(task_id=task_id, task_type="ambiguous_task", ambiguity=1.0)

    def _augment_relationship_profile(
        self, profile: TaskProfile, query: str, intent: str,
    ) -> TaskProfile:
        """Add KG / multi-source capabilities without rewiring non-KG tasks.

        - ``relationship_query`` always wants KG.
        - ``complex_analysis`` gains KG only when a real traversal signal is
          present (so existing SQL+RAG analysis is unchanged).
        - A relationship task that also mentions a policy document or a
          strong analytics metric becomes a multi-tool task (RAG+KG / SQL+KG).
        """
        updates: dict[str, Any] = {}
        wants_kg = profile.requires_relationship_reasoning
        if intent == "relationship_query":
            wants_kg = True
            updates["requires_relationship_reasoning"] = True
        if intent == "complex_analysis" and has_relationship_signal(query):
            wants_kg = True
            updates.update(
                requires_relationship_reasoning=True,
                requires_multi_source=True,
            )
        if wants_kg and profile.task_type == "ambiguous_task":
            updates["task_type"] = "relationship_query"
        if wants_kg:
            if any(hint in query for hint in _KNOWLEDGE_HINTS):
                updates.update(
                    requires_unstructured_knowledge=True,
                    requires_multi_source=True,
                )
            if any(hint in query for hint in _DATA_ANALYSIS_HINTS):
                updates.update(
                    requires_structured_data=True,
                    requires_multi_source=True,
                )
        return profile.model_copy(update=updates) if updates else profile

    def _apply_kg_planning(
        self,
        query: str,
        intent: str,
        intent_conf: float,
        profile: TaskProfile,
        decision: RoutingDecision,
        errors: list[ErrorRecord],
    ) -> tuple[RoutingDecision, dict[str, Any] | None]:
        """Attach a validated read-only KG plan, or degrade honestly.

        Failure policy:

        1. multi-tool decision -> drop KG, keep the other tools;
        2. low-confidence relationship intent -> fall back to the existing
           SQL/RAG capability path (never guess a template);
        3. pure high-confidence KG -> explicit clarification/unsupported.
        """
        if decision.route_type == "clarification" or "kg" not in decision.tools:
            return decision, None

        result: KGPlanningResult = self._kg_planner.plan(query)
        audit: dict[str, Any] = {
            "intent": intent,
            "intent_confidence": intent_conf,
            "status": result.status,
            "source": result.source,
            "reason": result.reason,
            "error_code": result.error_code,
            "plan": _plan_audit(result.plan) if result.plan is not None else None,
        }

        if result.status == "planned" and result.plan is not None:
            try:
                planned = _apply_kg_plan(decision, result.plan)
            except Exception as exc:  # noqa: BLE001 - defensive; must not crash routing
                audit.update(
                    status="rejected",
                    error_code="plan_apply_failed",
                    reason=f"could not attach KG plan: {exc}",
                )
                errors.append(ErrorRecord(
                    stage="routing",
                    message=f"KG plan could not be attached: {exc}",
                    details={"kg_error": "plan_apply_failed"},
                ))
            else:
                audit.update(
                    status="applied",
                    route_type=planned.route_type,
                    tools=list(planned.tools),
                )
                logger.info(
                    "kg plan applied: templates=%s route=%s",
                    [s.template_id for s in result.plan.steps], planned.route_type,
                )
                return planned, audit

        detail = {"kg_error": result.error_code, "kg_status": result.status}
        other_tools = [tool for tool in decision.tools if tool != "kg"]
        if other_tools:
            degraded = _remove_kg(decision)
            audit.update(
                status="degraded",
                route_type=degraded.route_type,
                tools=list(degraded.tools),
            )
            errors.append(ErrorRecord(
                stage="routing",
                message=f"KG plan rejected; continuing without KG: {result.reason}",
                details=detail,
            ))
            return degraded, audit

        if intent_conf < 0.8:
            if intent == "relationship_query":
                fallback_profile = profile.model_copy(
                    update={"requires_relationship_reasoning": False}
                )
                if not (
                    fallback_profile.requires_structured_data
                    or fallback_profile.requires_unstructured_knowledge
                    or fallback_profile.requires_statistical_analysis
                ):
                    fallback_profile = fallback_profile.model_copy(
                        update={
                            "requires_structured_data": True,
                            "task_type": "structured_lookup",
                        }
                    )
                try:
                    fallback = _decide_validated(fallback_profile, self._policy)
                except Exception:  # noqa: BLE001 - fall through to clarification
                    fallback = None
                if fallback is not None and fallback.route_type != "clarification":
                    audit.update(
                        status="fallback",
                        route_type=fallback.route_type,
                        tools=list(fallback.tools),
                    )
                    errors.append(ErrorRecord(
                        stage="routing",
                        message=(
                            "low-confidence relationship intent had no KG template; "
                            f"fell back to {fallback.route_type}: {result.reason}"
                        ),
                        details=detail,
                    ))
                    return fallback, audit
            # Backwards-compatible routing: an LLM-lane relationship profile
            # with no rule-generated intent keeps the KG route, but without a
            # template.  Execution then refuses honestly (never guesses).
            audit.update(
                status="no_template",
                route_type=decision.route_type,
                tools=list(decision.tools),
            )
            errors.append(ErrorRecord(
                stage="routing",
                message=f"KG route selected without executable template: {result.reason}",
                details=detail,
            ))
            return decision, audit

        unsupported = _clarification_decision(
            f"KG template planning failed: {result.reason}", confidence=0.0,
        )
        audit.update(status="unsupported", route_type="clarification", tools=[])
        errors.append(ErrorRecord(
            stage="routing",
            message=f"no executable KG template for this relationship question: {result.reason}",
            details=detail,
        ))
        return unsupported, audit

    def _decide(self, profile: TaskProfile, errors: list[ErrorRecord]) -> RoutingDecision:
        try:
            return _decide_validated(profile, self._policy)
        except Exception as exc:  # noqa: BLE001
            errors.append(ErrorRecord(
                stage="routing", message=f"routing decision rejected: {exc}",
                details={"task_profile": profile.model_dump()},
            ))
            raise RoutingDecisionError(str(exc), details={"task_profile": profile.model_dump()}) from exc


def _decide_validated(profile: TaskProfile, policy: RoutingPolicy) -> RoutingDecision:
    """Rule-engine decision, re-validated through the strict Pydantic model.

    The policy engine is imported lazily as ``_decide_rule`` at module
    level so tests can monkeypatch ``tr._decide_rule`` to inject broken
    decisions and assert the rejection path.
    """
    decision = _decide_rule(profile, policy)
    # Re-validate through the model so any policy bug that produced an
    # inconsistent decision surfaces here, not at execution time.
    return RoutingDecision.model_validate(decision.model_dump())


def _clarification_decision(reason: str, *, confidence: float) -> RoutingDecision:
    return RoutingDecision(
        route_type="clarification",
        tools=[],
        execution_plan=[],
        reason=reason,
        confidence=confidence,
        requires_clarification=True,
    )


def _plan_audit(plan: KGPlan) -> list[dict[str, Any]]:
    return [
        {
            "step": index,
            "template_id": step.template_id,
            "parameters": dict(step.parameters),
            "purpose": step.purpose,
            "depends_on": list(step.depends_on),
        }
        for index, step in enumerate(plan.steps, start=1)
    ]


def _apply_kg_plan(decision: RoutingDecision, plan: KGPlan) -> RoutingDecision:
    """Expand a validated KG plan into the execution plan.

    The KG step is replaced by one or two KG steps (two only for a bounded
    name -> id lookup).  Steps after it are renumbered and their
    ``depends_on`` references remapped to the *last* replacement step.
    """
    mapping: dict[int, list[int]] = {}
    rebuilt: list[ExecutionStep] = []
    next_step = 1
    expanded = False

    for old in sorted(decision.execution_plan, key=lambda s: s.step):
        old_deps = [mapping[dep][-1] for dep in old.depends_on if dep in mapping]
        if old.tool == "kg" and not expanded:
            expanded = True
            replacement_ids: list[int] = []
            for index, plan_step in enumerate(plan.steps):
                deps = old_deps if index == 0 else [next_step - 1]
                rebuilt.append(ExecutionStep(
                    step=next_step,
                    tool="kg",
                    purpose=plan_step.purpose or old.purpose,
                    depends_on=list(deps),
                    template_id=plan_step.template_id,
                    parameters=dict(plan_step.parameters),
                ))
                replacement_ids.append(next_step)
                next_step += 1
            mapping[old.step] = replacement_ids
        else:
            rebuilt.append(ExecutionStep(
                step=next_step,
                tool=old.tool,
                purpose=old.purpose,
                depends_on=old_deps,
                template_id=old.template_id,
                parameters=dict(old.parameters),
            ))
            mapping[old.step] = [next_step]
            next_step += 1

    if not expanded:
        raise ValueError("decision declares the kg tool but has no kg execution step")
    route = decision.route_type
    if route != "multi_tool" and len(decision.tools) == 1:
        route = "kg"
    templates = ", ".join(step.template_id for step in plan.steps)
    return RoutingDecision(
        route_type=route,  # type: ignore[arg-type]
        tools=list(decision.tools),
        execution_plan=rebuilt,
        reason=f"{decision.reason}; KG plan: {templates}",
        confidence=decision.confidence,
    )


def _remove_kg(decision: RoutingDecision) -> RoutingDecision:
    """Drop KG from a multi-tool decision, keeping the other tools intact."""
    tools = [tool for tool in decision.tools if tool != "kg"]
    originals = [step for step in decision.execution_plan if step.tool != "kg"]
    if not tools or not originals:
        return _clarification_decision(
            "KG plan unavailable and no fallback tool remained", confidence=0.0,
        )
    mapping: dict[int, list[int]] = {}
    rebuilt: list[ExecutionStep] = []
    next_step = 1
    for old in sorted(originals, key=lambda s: s.step):
        deps = [mapping[dep][-1] for dep in old.depends_on if dep in mapping]
        rebuilt.append(ExecutionStep(
            step=next_step,
            tool=old.tool,
            purpose=old.purpose,
            depends_on=deps,
            template_id=old.template_id,
            parameters=dict(old.parameters),
        ))
        mapping[old.step] = [next_step]
        next_step += 1
    route = tools[0] if len(tools) == 1 else "multi_tool"
    return RoutingDecision(
        route_type=route,  # type: ignore[arg-type]
        tools=tools,
        execution_plan=rebuilt,
        reason=f"{decision.reason}; KG step dropped after planning failure",
        confidence=decision.confidence,
    )


def _plan_to_text(decision: RoutingDecision) -> str:
    if decision.route_type == "clarification":
        return "clarification"
    return " -> ".join(f"{s.step}:{s.tool}" for s in decision.execution_plan) or decision.route_type


__all__ = ["TaskRouterNode", "RoutingDecisionError", "TaskProfileProposal"]
