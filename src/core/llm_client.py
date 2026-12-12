"""Unified LLM client — the ONLY module allowed to call a model endpoint.

Phase 1 (Qwen, single primary model family):
- ``generate()``         -> plain text
- ``generate_structured()`` -> Pydantic-validated structured output
- API key comes from ``.env`` (``LLM_API_KEY``), never from code.
- On failure the client raises a unified :class:`LLMError` — business code
  must never see provider SDK exceptions.

Provider transport: OpenAI-compatible HTTP chat-completions API via ``httpx``
(Qwen is served through an OpenAI-compatible endpoint; no vendor SDK needed
and provider switching stays a config change).

When no ``LLM_API_KEY`` / endpoint is configured the client operates in
**offline deterministic mode** (see :class:`_OfflineBackend`), which makes
the whole pipeline testable without a live model. Offline mode is clearly
labelled in its outputs and is NEVER presented as a real model answer.
Multi-model routing is deliberately NOT implemented in Phase 1.
"""

from __future__ import annotations

import json
import logging
import os
import random
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from src.core.exceptions import LLMError

logger = logging.getLogger("eae.llm")

T = TypeVar("T", bound=BaseModel)

# ---------------------------------------------------------------------------
# Retry policy
# ---------------------------------------------------------------------------

# Retrying these wastes quota and can never succeed — the request itself is
# wrong (bad key, malformed body, unknown model).  Surface the real reason
# instead of the generic "failed after N attempts".
_NON_RETRYABLE_STATUS = frozenset({400, 401, 402, 403, 404, 405, 409, 413, 422})

_BACKOFF_BASE_SECONDS = 1.0
_BACKOFF_CAP_SECONDS = 30.0
_JITTER_SECONDS = 1.0
# ``Retry-After`` is the server telling us when the quota window reopens, so
# it is honored up to a generous ceiling — much higher than the backoff cap,
# which only bounds *our* guessing.
_RETRY_AFTER_CAP_SECONDS = 120.0
# A 429 is a quota *window*, not a network blip.  The old linear
# ``0.5 * (attempt + 1)`` slept 0.5s + 1.0s in total, which is far shorter
# than any real rate-limit window, so all three attempts landed inside the
# same window and every one came back 429 (see docs/phase3/EXPERIMENT_REPORT).
_RATE_LIMIT_EXTRA_RETRIES = 3


def _parse_retry_after(value: str | None) -> float | None:
    """Seconds from an HTTP ``Retry-After`` header (delta or HTTP-date)."""
    if not value:
        return None
    text = value.strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())

# ---------------------------------------------------------------------------
# .env loading (minimal KEY=VALUE parser, no external dependency)
# ---------------------------------------------------------------------------

_ENV_SECRETS = {"LLM_API_KEY", "MILVUS_PASSWORD", "NEO4J_PASSWORD"}
_ENV_FILE = Path(__file__).resolve().parent.parent.parent / ".env"
_ENV_LOADED = False


def _load_dotenv() -> None:
    """Load KEY=VALUE pairs from .env; real env vars always win."""
    global _ENV_LOADED
    if _ENV_LOADED or not _ENV_FILE.exists():
        _ENV_LOADED = True
        return
    for line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key in _ENV_SECRETS or key not in os.environ:
            os.environ[key] = value
    _ENV_LOADED = True


# ---------------------------------------------------------------------------
# LLM settings (from config/settings.yaml; secrets resolve from .env only)
# ---------------------------------------------------------------------------

_LLM_CONFIG_CACHE: dict[str, Any] | None = None


def _llm_config() -> dict[str, Any]:
    """Read the llm/embedding/milvus/rag sections once (no config_loader import cycle)."""
    global _LLM_CONFIG_CACHE
    if _LLM_CONFIG_CACHE is None:
        import yaml

        path = Path(__file__).resolve().parent.parent.parent / "config" / "settings.yaml"
        with path.open(encoding="utf-8") as fh:
            _LLM_CONFIG_CACHE = yaml.safe_load(fh) or {}
    return _LLM_CONFIG_CACHE


def _env_var(value: Any, fallback: str = "") -> str:
    """Resolve ``${VAR:-default}`` placeholders (config values may be strings)."""
    if not isinstance(value, str):
        return str(value)
    import re

    m = re.match(r"^\$\{([A-Za-z0-9_]+)(?::-(.*?))?\}$", value)
    if m:
        return os.environ.get(m.group(1), m.group(2) if m.group(2) is not None else fallback)
    return value


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------


class _BaseBackend:
    """Backend protocol: raw completion + structured (Pydantic-validated)."""

    def complete(self, system: str, user: str) -> str:
        raise NotImplementedError

    def complete_structured(self, system: str, user: str, model: type[T]) -> T:
        raise NotImplementedError


class _OfflineBackend(_BaseBackend):
    """Deterministic offline backend used when no endpoint/key is configured.

    It returns structurally-correct payloads derived from the prompt's
    declared schema so the pipeline (and its tests) run end-to-end. Every
    output carries ``"offline": true`` in its reason field so downstream
    stages and reports can tell it apart from a real model call.

    This is a test/offline facility, NOT a substitute for the model:
    SQL it produces is only as good as its keyword heuristics and is always
    executed through the read-only guard before reaching the answer node.
    """

    def complete(self, system: str, user: str) -> str:
        return json.dumps(
            {"offline": True, "text": user, "reason": "offline backend: no LLM endpoint configured"},
            ensure_ascii=False,
        )

    def complete_structured(self, system: str, user: str, model: type[T]) -> T:
        lowered = user.lower()
        payload: dict[str, Any]
        if "intent" in system.lower() or "intentresult" in system.lower():
            if any(k in user for k in (
                "下过哪些订单", "有哪些订单", "购买过", "发货了哪些", "属于哪个",
                "订单关联", "客户关联", "产品关联", "供应商关联", "关联路径",
                "图谱核对", "用图谱", "上下游", "多跳",
            )):
                intent = "relationship_query"
            elif ("结合" in user and ("数据" in user or "查询" in user)) or "以及" in user:
                intent = "complex_analysis"
            elif any(k in lowered for k in ("查询", "统计", "多少", "金额", "订单", "客户", "销售额", "营收")):
                intent = "data_query"
            elif any(k in lowered for k in ("政策", "制度", "规定", "标准", "报销", "流程", "手册", "规范")):
                intent = "knowledge_query"
            else:
                intent = "clarification"
            payload = {
                "intent": intent,
                "confidence": 0.9,
                "entities": [],
                "reason": "offline backend: keyword heuristic",
            }
        elif "text-to-sql" in system.lower() or "sqlresult" in system.lower() or "生成 sql" in system.lower():
            # Heuristic, clearly labelled — real Text-to-SQL needs a live LLM.
            if "客户" in user and ("最多" in user or "top" in lowered or "前" in user):
                payload = {
                    "sql": (
                        "SELECT c.CustomerName, COUNT(o.OrderID) AS order_count "
                        "FROM Sales_Orders o "
                        "JOIN Sales_Customers c ON c.CustomerID = o.CustomerID "
                        "GROUP BY c.CustomerName "
                        "ORDER BY order_count DESC "
                        "LIMIT 10"
                    ),
                    "rationale": "offline heuristic: 订单数最多的客户 = 按 CustomerName 聚合订单数排序",
                }
            else:
                payload = {
                    "sql": "SELECT 1 AS placeholder",
                    "rationale": (
                        "offline backend: cannot generate real SQL without a configured model. "
                        "Set LLM_API_KEY / LLM_BASE_URL in .env for real Text-to-SQL."
                    ),
                }
        else:
            payload = {"offline": True, "result": user}
        return model.model_validate(payload)


def _parse_json_payload(text: Any) -> Any:
    """Parse an LLM completion into a JSON value.

    Accepts a pre-parsed dict, a plain JSON string, or a JSON string wrapped
    in markdown `` ```json ... ``` `` fences (common provider behaviour).
    Fences are stripped *before* parsing so that fenced-but-valid output is
    not misreported as a parse failure.  Raises
    ``json.JSONDecodeError`` for genuinely unparsable content.
    """
    if isinstance(text, dict):
        return text
    raw = str(text).strip()
    if not raw:
        raise json.JSONDecodeError("Empty completion", str(text), 0)
    if raw.startswith("```"):
        # opening fence, optional language tag
        first_nl = raw.find("\n")
        body = raw[first_nl + 1:] if first_nl != -1 else raw[3:]
        if body.rstrip().endswith("```"):
            body = body.rstrip()[:-3]
        raw = body.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # OpenAI-compatible providers occasionally wrap the JSON in prose
        # ("Here is the result: {...}") even when asked for JSON only.
        # Decode the first object/array and ignore the surrounding text; a
        # genuinely truncated payload still raises.
        starts = [idx for idx in (raw.find("{"), raw.find("[")) if idx != -1]
        if not starts:
            raise
        decoded, _end = json.JSONDecoder().raw_decode(raw[min(starts):])
        return decoded


class _QwenOpenAIBackend(_BaseBackend):
    """OpenAI-compatible chat-completions endpoint (Qwen)."""

    def __init__(self) -> None:
        cfg = _llm_config()
        llm = cfg.get("llm", {})
        self.base_url = _env_var(llm.get("base_url", ""), os.environ.get("LLM_BASE_URL", ""))
        self.api_key = os.environ.get("LLM_API_KEY", "")
        self.model = _env_var(llm.get("model", ""), os.environ.get("LLM_MODEL", "qwen-max"))
        self.temperature = float(_env_var(llm.get("temperature", 0.2), "0.2"))
        self.max_tokens = int(_env_var(llm.get("max_tokens", 2048), "2048"))
        self.timeout = float(_env_var(llm.get("timeout_seconds", 60), "60"))
        self.max_retries = int(_env_var(llm.get("max_retries", 2), "2"))
        if not self.base_url:
            raise LLMError("LLM_BASE_URL is not set; cannot use the Qwen backend", retryable=False)

    def _retry_delay(self, attempt: int, response: httpx.Response | None) -> float:
        """Exponential backoff with jitter, honoring ``Retry-After``."""
        delay = min(_BACKOFF_BASE_SECONDS * (2 ** attempt), _BACKOFF_CAP_SECONDS)
        if response is not None:
            suggested = _parse_retry_after(response.headers.get("Retry-After"))
            if suggested is not None:
                # Never sleep *less* than the server asked for.
                delay = max(delay, min(suggested, _RETRY_AFTER_CAP_SECONDS))
        # Jitter: pipeline nodes fire LLM calls back to back, so a fixed
        # schedule makes every retry land on the limiter at the same instant
        # and keeps the rate-limit window open.
        return delay + random.uniform(0.0, _JITTER_SECONDS)

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        base_attempts = self.max_retries + 1
        max_attempts = base_attempts + _RATE_LIMIT_EXTRA_RETRIES
        last_error: Exception | None = None
        last_response: httpx.Response | None = None
        attempt = 0

        while attempt < max_attempts:
            try:
                # One client per call keeps the retry path simple; httpx
                # handles connection setup inside the per-attempt timeout.
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.post(
                        f"{self.base_url}/chat/completions", headers=headers, json=body
                    )
                    response.raise_for_status()
                    return response.json()
            except httpx.HTTPStatusError as exc:
                last_error, last_response = exc, exc.response
                if exc.response.status_code in _NON_RETRYABLE_STATUS:
                    # Fail fast with the real reason: a bad key or a malformed
                    # body will not improve on retry.
                    raise LLMError(
                        f"Qwen rejected the request (HTTP {exc.response.status_code}): {exc}",
                        retryable=False,
                    ) from exc
            except (httpx.HTTPError, json.JSONDecodeError) as exc:
                last_error = exc

            attempt += 1
            status = last_response.status_code if last_response is not None else None
            # Non-rate-limit failures stop at the configured attempt count;
            # 429s get the extended budget so they can outlast a quota window.
            exhausted = attempt >= base_attempts and status != 429
            if attempt >= max_attempts or exhausted:
                break
            time.sleep(self._retry_delay(attempt - 1, last_response))

        raise LLMError(
            f"Qwen request failed after {attempt} attempts: {last_error}",
            retryable=True,
        ) from last_error

    def _messages(self, system: str, user: str) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    def complete(self, system: str, user: str) -> str:
        data = self._post(
            {
                "model": self.model,
                "messages": self._messages(system, user),
                "temperature": self.temperature,
                "max_tokens": self.max_tokens,
            }
        )
        try:
            return str(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected response shape: {str(data)[:300]}", retryable=True) from exc

    def complete_structured(self, system: str, user: str, model: type[T]) -> T:
        schema = model.model_json_schema()
        if "title" in schema:
            del schema["title"]
        schema_json = json.dumps(schema, ensure_ascii=False, indent=2)
        instruction = (
            system
            + "\n\nRespond with a JSON object matching EXACTLY this JSON schema:\n"
            + schema_json
        )
        attempts = max(1, self.max_retries + 1)
        last_error: Exception | None = None
        for attempt in range(attempts):
            system_text = instruction
            if attempt:
                # A live model occasionally answers with prose or an empty
                # body.  Re-ask explicitly instead of failing the whole
                # pipeline on a recoverable formatting error.
                system_text += (
                    "\n\nYour previous reply was not valid JSON. Reply with ONLY "
                    "the JSON object: no prose, no markdown fences, no trailing text."
                )
            body = {
                "model": self.model,
                "messages": self._messages(system_text, user),
                "temperature": self.temperature,
                # A truncated JSON body (unterminated string) is a token-budget
                # failure, not a formatting one.  Grow the budget on each retry
                # so a long answer/claim list can still be parsed.
                "max_tokens": min(8192, self.max_tokens * (2 ** attempt)),
            }
            text = self._post(body).get("choices", [{}])[0].get("message", {}).get("content", "")
            try:
                raw = _parse_json_payload(text)
                return model.model_validate(raw)
            except ValidationError as exc:
                last_error = LLMError(
                    f"Structured output failed Pydantic validation: {exc.errors()[:3]}",
                    retryable=True,
                )
            except json.JSONDecodeError as exc:
                last_error = LLMError(
                    f"Model returned invalid JSON: {exc}", retryable=True
                )
            except LLMError as exc:  # empty body
                last_error = exc
            if attempt + 1 < attempts:
                time.sleep(self._retry_delay(attempt, None))
        assert last_error is not None
        raise LLMError(
            f"Structured output invalid after {attempts} attempt(s): {last_error}",
            retryable=True,
        ) from last_error


# ---------------------------------------------------------------------------
# Public client
# ---------------------------------------------------------------------------


class LLMClient:
    """Single entry point for all model access.

    Backend selection is explicit and environment-driven:

    - ``gateway`` passed / ``LLM_GATEWAY_ENABLED=1`` -> :class:`ModelGateway`
      (multi-model routing, fallback, budgets; Phase 5.1)
    - ``LLM_BASE_URL`` set          -> live Qwen OpenAI-compatible endpoint
    - ``LLM_FORCE_OFFLINE=1``      -> deterministic offline backend (tests)
    - otherwise                     -> offline backend (no endpoint configured)

    The public ``generate`` / ``generate_structured`` signatures are unchanged;
    ``task`` / ``node`` are optional keyword arguments used only by the
    gateway for routing and usage attribution.
    """

    def __init__(
        self,
        backend: _BaseBackend | None = None,
        gateway: Any | None = None,
    ) -> None:
        _load_dotenv()
        self._gateway: Any | None = gateway
        self._last_usage: Any | None = None
        self._backend: _BaseBackend | None = None
        if gateway is not None:
            self._attach_trace_sink(gateway)
            return
        if backend is not None:
            self._backend = backend
            return
        if os.environ.get("LLM_GATEWAY_ENABLED") == "1":
            try:
                from src.core.config_loader import get_settings
                from src.core.model_gateway import build_gateway_from_settings

                self._gateway = build_gateway_from_settings(get_settings().llm)
                self._attach_trace_sink(self._gateway)
                return
            except Exception as exc:  # noqa: BLE001 - fall back, never crash import
                logger.warning(
                    "model gateway misconfigured (%s); using legacy backend", exc,
                )
        if os.environ.get("LLM_FORCE_OFFLINE") == "1" or not os.environ.get("LLM_BASE_URL"):
            self._backend = _OfflineBackend()
        else:
            try:
                self._backend = _QwenOpenAIBackend()
            except LLMError:
                logger.warning("LLM endpoint misconfigured; falling back to offline backend")
                self._backend = _OfflineBackend()

    @staticmethod
    def _attach_trace_sink(gateway: Any) -> None:
        """Attach the Phase 5.2 usage sink when a gateway is in use."""
        try:
            from src.trace.integration import attach_usage_sink

            attach_usage_sink(gateway)
        except Exception:  # noqa: BLE001 - tracing is optional
            logger.warning("could not attach the trace usage sink", exc_info=True)

    @staticmethod
    def _current_node(node: str | None) -> str | None:
        """Use the enclosing trace stage when a caller does not name a node."""
        if node:
            return node
        try:
            from src.trace.context import get_trace_node

            return get_trace_node()
        except Exception:  # noqa: BLE001 - tracing is optional
            return None

    def _record_legacy_usage(
        self,
        system: str,
        user: str,
        output: str,
        *,
        started: float,
        node: str | None,
    ) -> None:
        """Best-effort trace record for the legacy single-backend path."""
        try:
            from src.trace.integration import (
                estimated_usage,
                record_usage,
                trace_enabled,
            )

            if not trace_enabled():
                return
            backend = self._backend
            model = str(
                getattr(backend, "model", "")
                or ("offline" if self.offline else type(backend).__name__)
            )
            provider = str(
                getattr(backend, "provider", "")
                or ("offline" if self.offline else "qwen")
            )
            usage = estimated_usage(
                system=system,
                user=user,
                output=output,
                model=model,
                provider=provider,
                latency_ms=(time.perf_counter() - started) * 1000.0,
                node=node,
                offline=self.offline,
            )
            record_usage(usage)
        except Exception:  # noqa: BLE001 - tracing must not break a call
            logger.warning("could not record legacy model usage", exc_info=True)

    @property
    def offline(self) -> bool:
        if self._gateway is not None:
            return bool(self._gateway.offline)
        return isinstance(self._backend, _OfflineBackend)

    @property
    def uses_gateway(self) -> bool:
        return self._gateway is not None

    @property
    def last_usage(self) -> Any | None:
        """Usage record of the most recent gateway call (``None`` otherwise)."""
        return self._last_usage

    def generate(
        self,
        system: str,
        user: str,
        *,
        task: str | None = None,
        node: str | None = None,
        model: str | None = None,
    ) -> str:
        """One free-text completion. Raises LLMError on failure."""
        node = self._current_node(node)
        if self._gateway is not None:
            try:
                result = self._gateway.generate(
                    system, user, task=task, node=node, model=model,
                )
            except LLMError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise LLMError(f"Gateway call failed: {exc}", retryable=False) from exc
            self._last_usage = result.usage
            return result.text
        assert self._backend is not None
        started = time.perf_counter()
        try:
            output = self._backend.complete(system, user)
        except LLMError:
            raise
        except Exception as exc:  # noqa: BLE001 - unify ALL provider errors
            raise LLMError(f"LLM call failed: {exc}", retryable=False) from exc
        self._record_legacy_usage(
            system, user, str(output), started=started, node=node,
        )
        return output

    def generate_structured(
        self,
        system: str,
        user: str,
        model: type[T],
        *,
        task: str | None = None,
        node: str | None = None,
        model_name: str | None = None,
    ) -> T:
        """One structured completion, always Pydantic-validated."""
        node = self._current_node(node)
        if self._gateway is not None:
            try:
                result = self._gateway.generate_structured(
                    system, user, model,
                    task=task, node=node, model=model_name,
                )
            except LLMError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise LLMError(
                    f"Gateway structured call failed: {exc}", retryable=False,
                ) from exc
            self._last_usage = result.usage
            return result.value
        assert self._backend is not None
        started = time.perf_counter()
        try:
            value = self._backend.complete_structured(system, user, model)
        except LLMError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise LLMError(f"Structured LLM call failed: {exc}", retryable=False) from exc
        try:
            rendered = value.model_dump_json()
        except Exception:  # noqa: BLE001 - duck-typed value from a test backend
            rendered = str(value)
        self._record_legacy_usage(
            system, user, rendered, started=started, node=node,
        )
        return value


__all__ = ["LLMClient"]
