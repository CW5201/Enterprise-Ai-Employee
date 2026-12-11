"""Unified exception hierarchy for the whole system.

Every custom exception inherits from :class:`AppError`, which carries a
machine-readable ``code`` (used by the API layer for structured error
responses) and ``details`` (free-form context for debugging).

Exception taxonomy (see FAILURE_HANDBOOK.md for the failure modes each
maps to):

- :class:`AppError`                base
- :class:`ConfigError`             settings.yaml / environment problems
- :class:`LLMError`                LLM service failure (retryable or not)
- :class:`SQLGuardError`           SQL safety guard rejected the statement
- :class:`SQLExecutionError`       DuckDB execution failure
- :class:`KnowledgeBaseError`      KB document access failure
- :class:`RetrievalError`          RAG retrieval failure
- :class:`EmbeddingUnavailableError` BGE-M3 model cannot be loaded
- :class:`RerankerUnavailableError` BGE-Reranker-v2-M3 cannot be loaded
- :class:`DatabaseError`           PostgreSQL infrastructure failure
- :class:`ValidationError`         claim-evidence verification rejection
"""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base class for all project-specific exceptions."""

    code = "app_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class ConfigError(AppError):
    """Configuration is missing or invalid."""

    code = "config_error"


class LLMError(AppError):
    """The LLM service could not complete the request."""

    code = "llm_error"

    def __init__(self, message: str, *, retryable: bool = True, **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.retryable = retryable


class BudgetExceededError(LLMError):
    """A model call would exceed a configured token / cost budget (Phase 5)."""

    code = "budget_exceeded"

    def __init__(self, message: str, **kwargs: Any) -> None:
        super().__init__(message, retryable=False, **kwargs)


class SQLGuardError(AppError):
    """The SQL safety guard rejected a statement."""

    code = "sql_guard_error"


class SQLExecutionError(AppError):
    """A statement was rejected by or failed on DuckDB."""

    code = "sql_execution_error"


class KnowledgeBaseError(AppError):
    """The knowledge base could not provide the requested documents."""

    code = "knowledge_base_error"


class RetrievalError(AppError):
    """Retrieval failed (index empty, embedding failure, ...)."""

    code = "retrieval_error"


class EmbeddingUnavailableError(RetrievalError):
    """The BGE-M3 embedding model could not be loaded.

    Raised ONLY when the formal (non-test) mode cannot produce a real
    BGE-M3 vector.  The hashing fallback is test-mode only and never
    used as a substitute for the model in production paths.
    """

    code = "embedding_unavailable"


class RerankerUnavailableError(RetrievalError):
    """The BGE-Reranker-v2-M3 model could not be loaded.

    Raised ONLY when the formal (non-test) mode cannot produce a real
    cross-encoder relevance score.  A fake / hash / random scorer is
    test-mode only and must never be a silent substitute for the model.
    """

    code = "reranker_unavailable"


class DatabaseError(AppError):
    """PostgreSQL infrastructure could not be configured or reached."""

    code = "database_error"


class ValidationError(AppError):
    """Claim-evidence verification rejected the answer."""

    code = "verification_error"


class ToolError(AppError):
    """A tool failed or was misused (unknown tool, bad input, ...)."""

    code = "tool_error"


class DatasetError(AppError):
    """The evaluation dataset was missing or malformed."""

    code = "dataset_error"


class CheckpointerError(AppError):
    """Checkpoint persistence failed (I/O, malformed state, ...)."""

    code = "checkpointer_error"


class FeedbackError(AppError):
    """The feedback-learning module failed to load or apply feedback."""

    code = "feedback_error"


class MetricsError(AppError):
    """Evaluation metric computation failed (bad inputs, schema mismatch)."""

    code = "metrics_error"


class ReporterError(AppError):
    """Report generation failed."""

    code = "reporter_error"


class RunnerError(AppError):
    """The evaluation runner failed to set up or finish a run."""

    code = "runner_error"


__all__ = [
    "AppError",
    "ConfigError",
    "LLMError",
    "BudgetExceededError",
    "SQLGuardError",
    "SQLExecutionError",
    "KnowledgeBaseError",
    "RetrievalError",
    "EmbeddingUnavailableError",
    "RerankerUnavailableError",
    "DatabaseError",
    "ValidationError",
    "ToolError",
    "DatasetError",
    "CheckpointerError",
    "FeedbackError",
    "MetricsError",
    "ReporterError",
    "RunnerError",
]
