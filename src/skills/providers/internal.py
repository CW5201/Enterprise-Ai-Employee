"""Internal capability providers for built-in skills (Phase 3.2).

These wrap the existing, already-governed tools (read-only DuckDB, controlled
statistics, ECharts payloads, Markdown report assembly) instead of duplicating
their logic.  Every provider returns :class:`CapabilityResult` and never raises
past the capability boundary.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from src.core.exceptions import SQLExecutionError, SQLGuardError
from src.core.sql_executor import SQLExecutor, default_database_path
from src.skills.models import CapabilityResult
from src.tools.analysis_tool import AnalysisTool
from src.tools.chart_tool import ChartTool
from src.tools.report_tool import ReportTool

__all__ = [
    "AnalysisProvider",
    "ChartProvider",
    "MetricsVerificationProvider",
    "ReportProvider",
    "SqlQueryProvider",
    "TextRenderProvider",
]


class SqlQueryProvider:
    """Read-only SQL over the business DuckDB database."""

    def __init__(
        self,
        *,
        executor: SQLExecutor | None = None,
        db_path: Path | str | None = None,
        max_rows: int = 1000,
    ) -> None:
        self._executor = executor or SQLExecutor(
            db_path=Path(db_path) if db_path is not None else default_database_path(),
            max_rows=max_rows,
        )

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        sql = str(arguments.get("sql", "") or "").strip()
        if not sql:
            return CapabilityResult(ok=False, error="`sql` must be non-empty")
        try:
            payload = self._executor.execute(sql)
        except SQLGuardError as exc:
            return CapabilityResult(
                ok=False, error=f"SQL guard rejected the statement: {exc.message}",
                metadata={"sql_guard": True, "details": exc.details},
            )
        except SQLExecutionError as exc:
            return CapabilityResult(
                ok=False, error=f"SQL execution failed: {exc.message}",
                metadata={"details": exc.details},
            )
        return CapabilityResult(
            ok=True,
            data=payload,
            metadata={
                "row_count": int(payload.get("row_count", 0)),
                "truncated": bool(payload.get("truncated", False)),
            },
        )


class AnalysisProvider:
    """Controlled statistics over a previous SQL result table."""

    def __init__(self, tool: AnalysisTool | None = None) -> None:
        self._tool = tool or AnalysisTool()

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        result = self._tool.run(
            operation=str(arguments.get("operation", "")),
            rows=arguments.get("rows"),
            columns=arguments.get("columns"),
            params=arguments.get("params") or {},
        )
        return CapabilityResult(
            ok=result.ok,
            data=result.data,
            error=result.error,
            metadata=dict(result.metadata or {}),
        )


class ChartProvider:
    """ECharts option builder over a previous result table."""

    def __init__(self, tool: ChartTool | None = None) -> None:
        self._tool = tool or ChartTool()

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        payload = self._tool.run(
            chart_type=str(arguments.get("chart_type", "bar")),
            dataframe_ref=arguments.get("dataframe_ref"),
            mapping=arguments.get("mapping") or {},
        )
        return CapabilityResult(
            ok=bool(payload.get("ok")),
            data=payload.get("data"),
            error=payload.get("error"),
            metadata=dict(payload.get("metadata") or {}),
        )


class ReportProvider:
    """Assemble a Markdown report from rendered sections and evidence."""

    def __init__(self, tool: ReportTool | None = None) -> None:
        self._tool = tool or ReportTool()

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        answer = arguments.get("answer")
        if not answer:
            answer = _render_sections(arguments.get("sections") or [])
        evidence = [
            _normalise_evidence(item) for item in (arguments.get("evidence") or [])
        ]
        charts = [item for item in (arguments.get("charts") or []) if item]
        verification = arguments.get("verification") or {}
        summary = {
            "supported_claims": int(verification.get("supported_claims", 0) or 0),
            "unsupported_claims": int(
                verification.get("unsupported_claims", 0) or 0
            ),
            "conflicts": int(verification.get("conflicts", 0) or 0),
        }
        payload = self._tool.run(
            answer=str(answer),
            evidence=evidence,
            charts=charts,
            question=str(arguments.get("question", "") or ""),
            verification_summary=summary,
        )
        return CapabilityResult(
            ok=bool(payload.get("ok")),
            data=payload.get("data"),
            error=payload.get("error"),
            metadata=dict(payload.get("metadata") or {}),
        )


class MetricsVerificationProvider:
    """Deterministic verification of a computed metric against its source.

    Phase 4 owns the full claim-evidence verifier used by the chat pipeline.
    This provider is the Skill Center's *cheap* gate: it proves the SQL source
    returned rows and the analysis result is finite before a report is built.
    """

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        source = arguments.get("source") or {}
        analysis = arguments.get("analysis") or {}
        min_rows = int(arguments.get("min_rows", 1) or 1)
        row_count = int(source.get("row_count", len(source.get("rows") or [])) or 0)
        result = analysis.get("result", analysis) if isinstance(analysis, dict) else {}

        checks: list[dict[str, Any]] = [
            {
                "name": "source_rows",
                "ok": row_count >= min_rows,
                "detail": f"source returned {row_count} row(s), minimum {min_rows}",
            }
        ]
        numeric = _numeric_leaves(result)
        checks.append(
            {
                "name": "numeric_metric",
                "ok": bool(numeric) and all(math.isfinite(value) for value in numeric),
                "detail": f"found {len(numeric)} finite numeric metric(s)",
            }
        )
        supported = all(check["ok"] for check in checks)
        return CapabilityResult(
            ok=supported,
            data={
                "status": "supported" if supported else "unsupported",
                "checks": checks,
                "supported_claims": 1 if supported else 0,
                "unsupported_claims": 0 if supported else 1,
                "conflicts": 0,
            },
            error=None if supported else "metric verification failed",
        )


class TextRenderProvider:
    """Safe ``str.format`` renderer for subjects / bodies / task questions."""

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        template = str(arguments.get("template", "") or "")
        values = arguments.get("values") or {}
        if not isinstance(values, dict):
            return CapabilityResult(ok=False, error="`values` must be an object")
        try:
            text = template.format(**values)
        except (KeyError, IndexError, ValueError) as exc:
            return CapabilityResult(
                ok=False, error=f"template rendering failed: {exc}",
            )
        return CapabilityResult(ok=True, data={"text": text})


def _render_sections(sections: list[Any]) -> str:
    lines: list[str] = []
    for section in sections:
        if not isinstance(section, dict):
            lines.append(str(section))
            continue
        title = str(section.get("title", "") or "")
        if title:
            lines.append(f"### {title}")
        data = section.get("data")
        if isinstance(data, str):
            lines.append(data)
        else:
            try:
                lines.append(
                    "```json\n"
                    + json.dumps(data, ensure_ascii=False, indent=2, default=str)
                    + "\n```"
                )
            except (TypeError, ValueError):
                lines.append(str(data))
        lines.append("")
    return "\n".join(lines).strip() or "（无内容）"


def _normalise_evidence(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {"source_type": "skill", "source_ref": "unknown", "content": str(item)}
    payload = item.get("payload")
    content = item.get("content")
    if content is None and payload is not None:
        content = json.dumps(payload, ensure_ascii=False, default=str)
    return {
        "source_type": str(item.get("source_type", "skill")),
        "source_ref": str(item.get("source_ref", "skill")),
        "content": str(content or ""),
        "payload": payload if isinstance(payload, dict) else {},
    }


def _numeric_leaves(value: Any) -> list[float]:
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, dict):
        found: list[float] = []
        for item in value.values():
            found.extend(_numeric_leaves(item))
        return found
    if isinstance(value, list):
        found = []
        for item in value:
            found.extend(_numeric_leaves(item))
        return found
    return []
