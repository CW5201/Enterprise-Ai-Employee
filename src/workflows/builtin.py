"""Built-in workflow definitions (Phase 4.2).

Each built-in workflow wraps one of the Phase 3 skills so a deployment gets an
immediately runnable, resumable workflow.  The Phase 4.3 Workflow Designer will
add user-defined definitions on top of the same model.
"""

from __future__ import annotations

from src.workflows.models import (
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowStep,
)

__all__ = ["build_builtin_workflow_registry", "builtin_workflows"]


def _weekly_report_flow() -> WorkflowDefinition:
    return WorkflowDefinition(
        key="weekly_report_flow",
        name="周报生成工作流",
        description="运行周报技能；勾选发送邮件时在发送前请求人工审批。",
        steps=[
            WorkflowStep(
                id="report",
                skill="weekly_report",
                description="生成周报（可选邮件需审批）",
                inputs={
                    "question": {"$input": "question", "default": "企业周报"},
                    "send_email": {"$input": "send_email", "default": False},
                    "recipient": {"$input": "recipient", "default": ""},
                },
            ),
        ],
    )


def _business_analysis_flow() -> WorkflowDefinition:
    return WorkflowDefinition(
        key="business_analysis_flow",
        name="经营分析工作流",
        description="运行经营分析技能（客户销售洞察与报告）。",
        steps=[
            WorkflowStep(
                id="analysis",
                skill="business_analysis",
                description="生成经营分析报告",
                inputs={
                    "question": {"$input": "question", "default": "经营分析"},
                    "top_n": {"$input": "top_n", "default": 5},
                },
            ),
        ],
    )


def _meeting_flow() -> WorkflowDefinition:
    return WorkflowDefinition(
        key="meeting_flow",
        name="会议管理工作流",
        description="创建日程 / 任务 / 邀请邮件，三个写操作在执行前请求人工审批。",
        steps=[
            WorkflowStep(
                id="meeting",
                skill="meeting_management",
                description="安排会议并发送邀请（写操作需审批）",
                inputs={
                    "title": {"$input": "title"},
                    "start": {"$input": "start"},
                    "end": {"$input": "end"},
                    "attendees": {"$input": "attendees"},
                    "description": {"$input": "description", "default": ""},
                },
            ),
        ],
    )


def _task_followup_flow() -> WorkflowDefinition:
    return WorkflowDefinition(
        key="task_followup_flow",
        name="任务催办工作流",
        description="识别逾期任务并发送催办邮件（发送前请求人工审批）。",
        steps=[
            WorkflowStep(
                id="followup",
                skill="task_followup",
                description="发送任务催办提醒",
                inputs={
                    "recipient": {"$input": "recipient"},
                    "status": {"$input": "status", "default": ""},
                    "limit": {"$input": "limit", "default": 50},
                    "as_of": {"$input": "as_of", "default": ""},
                    "max_age_hours": {"$input": "max_age_hours", "default": 24},
                },
            ),
        ],
    )


def builtin_workflows() -> list[WorkflowDefinition]:
    """Fresh definitions (registry lifecycle mutations stay registry-local)."""
    return [
        _weekly_report_flow(),
        _business_analysis_flow(),
        _meeting_flow(),
        _task_followup_flow(),
    ]


def build_builtin_workflow_registry() -> WorkflowRegistry:
    registry = WorkflowRegistry()
    for definition in builtin_workflows():
        registry.register(definition)
    return registry
