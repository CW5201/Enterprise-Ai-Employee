"""Built-in Enterprise skills (Phase 3.2).

Four declarative skills run over the same capability model:

- ``weekly_report`` — weekly sales SQL → growth analysis → chart → report →
  optional email (high risk, blocked without approval);
- ``business_analysis`` — top-customer SQL → top-N analysis → deterministic
  verification → chart → report;
- ``meeting_management`` — calendar lookup → event creation → task creation →
  invitation email (all writes high risk, blocked without approval);
- ``task_followup`` — task lookup → overdue/stuck detection → reminder email
  (send high risk, blocked without approval).

The SQL targets the real WWI dataset shipped in ``data/runtime/wwi.duckdb``.
"""

from __future__ import annotations

from typing import Any

from src.skills.models import SkillDefinition, SkillStep
from src.skills.registry import SkillRegistry

__all__ = [
    "BUSINESS_ANALYSIS_SQL",
    "WEEKLY_SALES_SQL",
    "build_builtin_registry",
    "builtin_skills",
]

WEEKLY_SALES_SQL = """
SELECT date_trunc('week', i.InvoiceDate) AS week,
       ROUND(SUM(l.ExtendedPrice), 2) AS total_sales
FROM Sales_Invoices i
JOIN Sales_InvoiceLines l ON l.InvoiceID = i.InvoiceID
WHERE i.InvoiceDate IS NOT NULL
GROUP BY 1
ORDER BY 1
LIMIT 12
""".strip()

BUSINESS_ANALYSIS_SQL = """
SELECT c.CustomerName AS customer,
       ROUND(SUM(l.ExtendedPrice), 2) AS total_sales
FROM Sales_Customers c
JOIN Sales_Invoices i ON i.CustomerID = c.CustomerID
JOIN Sales_InvoiceLines l ON l.InvoiceID = i.InvoiceID
GROUP BY 1
ORDER BY total_sales DESC
LIMIT 10
""".strip()


def _step(
    step_id: str,
    capability: str,
    input: dict[str, Any],
    *,
    description: str = "",
    risk_level: str = "low",
    requires_approval: bool = False,
    required: bool = True,
    when: Any = None,
    on_missing: str = "fail",
    on_error: str = "fail",
) -> SkillStep:
    return SkillStep(
        id=step_id,
        capability=capability,
        description=description,
        input=input,
        risk_level=risk_level,
        requires_approval=requires_approval,
        required=required,
        when=when,
        on_missing=on_missing,
        on_error=on_error,
    )


def _weekly_report() -> SkillDefinition:
    return SkillDefinition(
        name="weekly_report",
        version="1.0.0",
        description="周报生成：SQL 指标 → 分析 → 图表 → 报告 → 可选邮件（需审批）",
        tags=("report", "weekly", "sales"),
        permissions=("tasks:read",),
        input_schema={
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "报告主题（可选）",
                },
                "send_email": {
                    "type": "boolean",
                    "default": False,
                    "description": "是否发送周报邮件（需要审批）",
                },
                "recipient": {
                    "type": "string",
                    "description": "收件人（send_email=true 时必填）",
                },
            },
            "additionalProperties": False,
        },
        steps=[
            _step(
                "weekly_sales",
                "sql.query",
                {"sql": WEEKLY_SALES_SQL},
                description="按周聚合销售额（真实 DuckDB）",
            ),
            _step(
                "growth",
                "analysis.compute",
                {
                    "operation": "growth_rate",
                    "rows": {"$step": "weekly_sales", "path": "rows"},
                    "columns": {"$step": "weekly_sales", "path": "columns"},
                    "params": {"value": "total_sales"},
                },
                description="计算首末周销售增长率",
            ),
            _step(
                "chart",
                "chart.build",
                {
                    "chart_type": "line",
                    "dataframe_ref": {"$step": "weekly_sales"},
                    "mapping": {
                        "x": "week",
                        "y": "total_sales",
                        "title": "周销售额趋势",
                    },
                },
                description="生成 ECharts 折线图数据",
            ),
            _step(
                "report",
                "report.assemble",
                {
                    "question": {
                        "$input": "question",
                        "default": "周报生成",
                    },
                    "sections": [
                        {"title": "周销售额", "data": {"$step": "weekly_sales"}},
                        {"title": "增长分析", "data": {"$step": "growth"}},
                        {"title": "图表", "data": {"$step": "chart"}},
                    ],
                    "charts": [{"$step": "chart"}],
                    "evidence": [
                        {
                            "source_type": "duckdb",
                            "source_ref": "Sales_Invoices + Sales_InvoiceLines",
                            "content": "周销售额聚合查询结果",
                            "payload": {"$step": "weekly_sales"},
                        }
                    ],
                },
                description="装配 Markdown 报告",
            ),
            _step(
                "subject",
                "text.render",
                {
                    "template": "周报：{question}",
                    "values": {
                        "question": {
                            "$input": "question",
                            "default": "企业周报",
                        }
                    },
                },
            ),
            _step(
                "body",
                "text.render",
                {
                    "template": "{report}",
                    "values": {
                        "report": {
                            "$step": "report",
                            "path": "report_markdown",
                        }
                    },
                },
            ),
            _step(
                "notify",
                "email.send",
                {
                    "to": {"$input": "recipient", "default": ""},
                    "subject": {"$step": "subject", "path": "text"},
                    "body": {"$step": "body", "path": "text"},
                },
                description="发送周报邮件",
                risk_level="high",
                required=False,
                when={"$input": "send_email", "default": False},
                on_error="skip",
            ),
        ],
    )


def _business_analysis() -> SkillDefinition:
    return SkillDefinition(
        name="business_analysis",
        version="1.0.0",
        description="经营分析：客户销售 SQL → Top-N 分析 → 校验 → 图表 → 报告",
        tags=("analysis", "sales", "customers"),
        permissions=("tasks:read",),
        input_schema={
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "top_n": {"type": "integer", "minimum": 1, "maximum": 10},
            },
            "additionalProperties": False,
        },
        steps=[
            _step(
                "top_customers",
                "sql.query",
                {"sql": BUSINESS_ANALYSIS_SQL},
                description="按客户聚合销售额（真实 DuckDB）",
            ),
            _step(
                "top_n",
                "analysis.compute",
                {
                    "operation": "top_n",
                    "rows": {"$step": "top_customers", "path": "rows"},
                    "columns": {"$step": "top_customers", "path": "columns"},
                    "params": {
                        "value": "total_sales",
                        "n": {"$input": "top_n", "default": 5},
                    },
                },
                description="取销售额最高的客户",
            ),
            _step(
                "verify",
                "verification.check",
                {
                    "source": {"$step": "top_customers"},
                    "analysis": {"$step": "top_n"},
                    "min_rows": 1,
                },
                description="校验数据源与分析结果",
            ),
            _step(
                "chart",
                "chart.build",
                {
                    "chart_type": "bar",
                    "dataframe_ref": {"$step": "top_customers"},
                    "mapping": {
                        "x": "customer",
                        "y": "total_sales",
                        "title": "客户销售额 Top",
                    },
                },
            ),
            _step(
                "report",
                "report.assemble",
                {
                    "question": {
                        "$input": "question",
                        "default": "经营分析",
                    },
                    "sections": [
                        {"title": "客户销售额", "data": {"$step": "top_customers"}},
                        {"title": "Top-N 分析", "data": {"$step": "top_n"}},
                        {"title": "校验结论", "data": {"$step": "verify"}},
                        {"title": "图表", "data": {"$step": "chart"}},
                    ],
                    "charts": [{"$step": "chart"}],
                    "verification": {"$step": "verify"},
                    "evidence": [
                        {
                            "source_type": "duckdb",
                            "source_ref": "Sales_Customers + Sales_Invoices + Sales_InvoiceLines",
                            "content": "客户销售额聚合查询结果",
                            "payload": {"$step": "top_customers"},
                        },
                        {
                            "source_type": "verification",
                            "source_ref": "metrics-verification",
                            "content": "数据源行数与指标有限性校验",
                            "payload": {"$step": "verify"},
                        },
                    ],
                },
            ),
        ],
    )


def _meeting_management() -> SkillDefinition:
    return SkillDefinition(
        name="meeting_management",
        version="1.0.0",
        description="会议管理：日历查询 → 创建日程 → 创建任务 → 邀请邮件（写操作需审批）",
        tags=("meeting", "calendar", "tasks", "email"),
        permissions=("tasks:read", "tasks:write"),
        input_schema={
            "type": "object",
            "properties": {
                "title": {"type": "string", "minLength": 1},
                "start": {"type": "string", "minLength": 1},
                "end": {"type": "string", "minLength": 1},
                "attendees": {"type": "string", "minLength": 1},
                "description": {"type": "string"},
            },
            "required": ["title", "start", "end", "attendees"],
            "additionalProperties": False,
        },
        steps=[
            _step(
                "existing",
                "calendar.list",
                {
                    "start": {"$input": "start"},
                    "end": {"$input": "end"},
                },
                description="查询时间范围内的已有日程",
            ),
            _step(
                "task_text",
                "text.render",
                {
                    "template": "准备并跟进会议：{title}（{start}）",
                    "values": {
                        "title": {"$input": "title"},
                        "start": {"$input": "start"},
                    },
                },
            ),
            _step(
                "create_event",
                "calendar.create",
                {
                    "title": {"$input": "title"},
                    "start": {"$input": "start"},
                    "end": {"$input": "end"},
                    "description": {"$input": "description", "default": ""},
                    "attendees": {"$input": "attendees"},
                },
                description="创建会议日程",
                risk_level="high",
            ),
            _step(
                "create_task",
                "tasks.create",
                {
                    "question": {"$step": "task_text", "path": "text"},
                },
                description="创建会议准备任务",
                risk_level="high",
            ),
            _step(
                "invite_subject",
                "text.render",
                {
                    "template": "会议邀请：{title}",
                    "values": {"title": {"$input": "title"}},
                },
            ),
            _step(
                "invite_body",
                "text.render",
                {
                    "template": (
                        "您好，\n\n会议「{title}」将于 {start} 至 {end} 举行。\n"
                        "会议说明：{description}\n\n请准时参加。"
                    ),
                    "values": {
                        "title": {"$input": "title"},
                        "start": {"$input": "start"},
                        "end": {"$input": "end"},
                        "description": {
                            "$input": "description",
                            "default": "无",
                        },
                    },
                },
            ),
            _step(
                "invite",
                "email.send",
                {
                    "to": {"$input": "attendees"},
                    "subject": {"$step": "invite_subject", "path": "text"},
                    "body": {"$step": "invite_body", "path": "text"},
                },
                description="发送会议邀请邮件",
                risk_level="high",
            ),
        ],
    )


def _task_followup() -> SkillDefinition:
    return SkillDefinition(
        name="task_followup",
        version="1.0.0",
        description="任务催办：任务查询 → 逾期/停滞识别 → 催办邮件（发送需审批）",
        tags=("tasks", "followup", "email"),
        permissions=("tasks:read", "tasks:write"),
        input_schema={
            "type": "object",
            "properties": {
                "recipient": {"type": "string", "minLength": 3},
                "status": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                "as_of": {"type": "string"},
                "max_age_hours": {"type": "number", "minimum": 1},
            },
            "required": ["recipient"],
            "additionalProperties": False,
        },
        steps=[
            _step(
                "tasks",
                "tasks.list",
                {
                    "status": {"$input": "status", "default": ""},
                    "limit": {"$input": "limit", "default": 50},
                },
                description="通过真实 Task API 查询任务",
            ),
            _step(
                "overdue",
                "tasks.overdue",
                {
                    "tasks": {"$step": "tasks", "path": "tasks"},
                    "as_of": {"$input": "as_of", "default": ""},
                    "max_age_hours": {
                        "$input": "max_age_hours",
                        "default": 24,
                    },
                },
                description="识别逾期 / 停滞任务",
            ),
            _step(
                "subject",
                "text.render",
                {
                    "template": "任务催办提醒（{count} 项）",
                    "values": {"count": {"$step": "overdue", "path": "count"}},
                },
            ),
            _step(
                "body",
                "text.render",
                {
                    "template": (
                        "以下任务已逾期或停滞，请尽快跟进：\n\n{summary}\n\n"
                        "统计时间：{as_of}"
                    ),
                    "values": {
                        "summary": {"$step": "overdue", "path": "summary"},
                        "as_of": {"$step": "overdue", "path": "as_of"},
                    },
                },
            ),
            _step(
                "reminder",
                "email.send",
                {
                    "to": {"$input": "recipient"},
                    "subject": {"$step": "subject", "path": "text"},
                    "body": {"$step": "body", "path": "text"},
                },
                description="发送任务催办邮件",
                risk_level="high",
            ),
        ],
    )


def builtin_skills() -> list[SkillDefinition]:
    """Fresh definitions (registry lifecycle mutations stay registry-local)."""
    return [
        _weekly_report(),
        _business_analysis(),
        _meeting_management(),
        _task_followup(),
    ]


def build_builtin_registry() -> SkillRegistry:
    registry = SkillRegistry()
    for skill in builtin_skills():
        registry.register(skill)
    return registry
