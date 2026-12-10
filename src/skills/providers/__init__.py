"""Capability providers used by the built-in skills (Phase 3.2)."""

from __future__ import annotations

from src.skills.providers.internal import (
    AnalysisProvider,
    ChartProvider,
    MetricsVerificationProvider,
    ReportProvider,
    SqlQueryProvider,
    TextRenderProvider,
)
from src.skills.providers.remote import (
    CalendarProvider,
    EmailProvider,
    TaskOverdueProvider,
    TasksProvider,
)

__all__ = [
    "AnalysisProvider",
    "CalendarProvider",
    "ChartProvider",
    "EmailProvider",
    "MetricsVerificationProvider",
    "ReportProvider",
    "SqlQueryProvider",
    "TaskOverdueProvider",
    "TasksProvider",
    "TextRenderProvider",
]
