"""Model Gateway — multi-provider routing, fallback, budgets and usage (Phase 5.1).

Phase 1 exposed a single Qwen-compatible backend through :class:`LLMClient`.
Phase 5 adds a gateway layer *behind* the same client interface so business
code keeps calling ``generate`` / ``generate_structured`` unchanged:

- a catalog of :class:`ModelSpec` entries (provider, endpoint, price, limits);
- routing by task / node / explicit model name;
- an ordered fallback chain (first healthy model wins);
- per-call token budget and per-task cost budget;
- a process-local :class:`UsageLedger` with token and cost aggregation.

The gateway is **opt-in** (``LLM_GATEWAY_ENABLED=1``).  When disabled the
legacy single-backend path in :mod:`src.core.llm_client` is used exactly as
before, so existing deployments are unaffected.

Only OpenAI-compatible HTTP endpoints are supported for now; the offline
backend is also exposed as a model so tests can run without a live provider.
No secrets are stored here: API keys are read from the environment variable
named by ``ModelSpec.api_key_env``.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import random
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from src.core.exceptions import BudgetExceededError, LLMError

logger = logging.getLogger("eae.model_gateway")

T = TypeVar("T", bound=BaseModel)

# ---------------------------------------------------------------------------
# Retry policy (mirrors src.core.llm_client; duplicated to avoid an import
# cycle because llm_client imports this module).
# ---------------------------------------------------------------------------

_NON_RETRYABLE_STATUS = frozenset({400, 401, 402, 403, 404, 405, 409, 413, 422})
_BACKOFF_BASE_SECONDS = 1.0
_BACKOFF_CAP_SECONDS = 30.0
_JITTER_SECONDS = 1.0
_RETRY_AFTER_CAP_SECONDS = 120.0
_RATE_LIMIT_EXTRA_RETRIES = 3


def _parse_retry_after(value: str | None) -> float | None:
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


def _estimate_tokens(text: str) -> int:
    """Cheap deterministic token estimate (≈ 4 characters per token)."""
    return max(1, (len(text) + 3) // 4) if text else 0


def _iso_now() -> str:
    return datetime.now(UTC).isoformat()


# ---------------------------------------------------------------------------
# Public data types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelSpec:
    """One configured model endpoint."""

    name: str
    provider: str = "openai"
    base_url: str = ""
    api_key_env: str = "LLM_API_KEY"
    model: str = ""
    temperature: float = 0.2
    max_tokens: int = 2048
    timeout_seconds: float = 60.0
    max_retries: int = 2
    input_cost_per_1m: float = 0.0
    output_cost_per_1m: float = 0.0
    context_window: int = 0
    enabled: bool = True

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, default_name: str = "") -> ModelSpec:
        name = str(data.get("name") or default_name).strip()
        provider = str(data.get("provider") or "openai").strip().lower()
        return cls(
            name=name,
            provider=provider,
            base_url=str(data.get("base_url") or ""),
            api_key_env=str(data.get("api_key_env") or "LLM_API_KEY"),
            model=str(data.get("model") or name),
            temperature=float(data.get("temperature", 0.2)),
            max_tokens=int(data.get("max_tokens", 2048)),
            timeout_seconds=float(data.get("timeout_seconds", 60)),
            max_retries=int(data.get("max_retries", 2)),
            input_cost_per_1m=float(data.get("input_cost_per_1m", 0.0)),
            output_cost_per_1m=float(data.get("output_cost_per_1m", 0.0)),
            context_window=int(data.get("context_window", 0)),
            enabled=bool(data.get("enabled", True)),
        )


@dataclass(frozen=True)
class BudgetPolicy:
    """Hard limits; ``0`` means unlimited."""

    max_tokens_per_call: int = 0
    max_cost_usd_per_task: float = 0.0


@dataclass
class Usage:
    task: str | None
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: float
    latency_ms: float
    attempts: int
    fallback_from: str | None = None
    node: str | None = None
    offline: bool = False
    estimated_tokens: bool = False
    created_at: str = field(default_factory=_iso_now)

    def as_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "model": self.model,
            "provider": self.provider,
            "node": self.node,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": round(self.cost_usd, 8),
            "latency_ms": round(self.latency_ms, 3),
            "attempts": self.attempts,
            "fallback_from": self.fallback_from,
            "offline": self.offline,
            "estimated_tokens": self.estimated_tokens,
            "created_at": self.created_at,
        }


@dataclass
class GatewayResult:
    """Text (or parsed value) plus the usage record for one call."""

    text: str
    usage: Usage
    value: Any | None = None


@dataclass
class ProviderResult:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_tokens: bool = False


# ---------------------------------------------------------------------------
# Usage ledger
# ---------------------------------------------------------------------------


class UsageLedger:
    """Thread-safe, process-local record of model calls.

    ``sink`` is an optional best-effort callback invoked once per record (the
    Phase 5.2 trace store attaches one so calls are persisted without changing
    any caller).  A failing sink is logged and never breaks the model call.
    """

    def __init__(self, sink: Any | None = None) -> None:
        self._entries: list[Usage] = []
        self._sink = sink
        self._lock = threading.Lock()

    def set_sink(self, sink: Any | None) -> None:
        with self._lock:
            self._sink = sink

    def record(self, usage: Usage) -> None:
        with self._lock:
            self._entries.append(usage)
            sink = self._sink
        if sink is not None:
            try:
                sink(usage)
            except Exception:  # noqa: BLE001 - observability is best-effort
                logger.warning("usage ledger sink failed", exc_info=True)

    def entries(self) -> list[Usage]:
        with self._lock:
            return list(self._entries)

    def snapshot(self) -> list[dict[str, Any]]:
        return [entry.as_dict() for entry in self.entries()]

    def totals(self, *, task: str | None = None) -> dict[str, Any]:
        entries = [
            entry for entry in self.entries()
            if task is None or entry.task == task
        ]
        return {
            "calls": len(entries),
            "prompt_tokens": sum(e.prompt_tokens for e in entries),
            "completion_tokens": sum(e.completion_tokens for e in entries),
            "total_tokens": sum(e.total_tokens for e in entries),
            "cost_usd": round(sum(e.cost_usd for e in entries), 8),
        }

    def task_totals(self, task: str) -> dict[str, Any]:
        return self.totals(task=task)

    def reset(self) -> None:
        with self._lock:
            self._entries.clear()


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------


class ModelProvider(Protocol):
    spec: ModelSpec

    def complete(
        self, system: str, user: str, *, max_tokens: int,
    ) -> ProviderResult: ...

    def complete_structured(
        self, system: str, user: str, model: type[T], *, max_tokens: int,
    ) -> tuple[T, ProviderResult]: ...


def _parse_json_payload(text: Any) -> Any:
    if isinstance(text, dict):
        return text
    raw = str(text).strip()
    if not raw:
        raise json.JSONDecodeError("Empty completion", str(text), 0)
    if raw.startswith("```"):
        first_nl = raw.find("\n")
        body = raw[first_nl + 1:] if first_nl != -1 else raw[3:]
        if body.rstrip().endswith("```"):
            body = body.rstrip()[:-3]
        raw = body.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        starts = [idx for idx in (raw.find("{"), raw.find("[")) if idx != -1]
        if not starts:
            raise
        decoded, _end = json.JSONDecoder().raw_decode(raw[min(starts):])
        return decoded


class OpenAICompatibleProvider:
    """OpenAI-compatible chat-completions transport."""

    def __init__(self, spec: ModelSpec) -> None:
        if not spec.base_url:
            raise LLMError(
                f"model {spec.name!r} has no base_url; cannot use HTTP provider",
                retryable=False,
            )
        self.spec = spec

    def _retry_delay(
        self, attempt: int, response: httpx.Response | None,
    ) -> float:
        delay = min(
            _BACKOFF_BASE_SECONDS * (2 ** attempt), _BACKOFF_CAP_SECONDS,
        )
        if response is not None:
            suggested = _parse_retry_after(response.headers.get("Retry-After"))
            if suggested is not None:
                delay = max(delay, min(suggested, _RETRY_AFTER_CAP_SECONDS))
        return delay + random.uniform(0.0, _JITTER_SECONDS)

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        api_key = os.environ.get(self.spec.api_key_env, "")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        base_attempts = max(1, self.spec.max_retries + 1)
        max_attempts = base_attempts + _RATE_LIMIT_EXTRA_RETRIES
        last_error: Exception | None = None
        last_response: httpx.Response | None = None
        attempt = 0
        while attempt < max_attempts:
            try:
                with httpx.Client(timeout=self.spec.timeout_seconds) as client:
                    response = client.post(
                        f"{self.spec.base_url}/chat/completions",
                        headers=headers,
                        json=body,
                    )
                    response.raise_for_status()
                    return response.json()
            except httpx.HTTPStatusError as exc:
                last_error, last_response = exc, exc.response
                if exc.response.status_code in _NON_RETRYABLE_STATUS:
                    raise LLMError(
                        f"{self.spec.name} rejected the request "
                        f"(HTTP {exc.response.status_code}): {exc}",
                        retryable=False,
                    ) from exc
            except (httpx.HTTPError, json.JSONDecodeError) as exc:
                last_error = exc
            attempt += 1
            status = (
                last_response.status_code if last_response is not None else None
            )
            exhausted = attempt >= base_attempts and status != 429
            if attempt >= max_attempts or exhausted:
                break
            time.sleep(self._retry_delay(attempt - 1, last_response))
        raise LLMError(
            f"{self.spec.name} request failed after {attempt} attempts: "
            f"{last_error}",
            retryable=True,
        ) from last_error

    def _messages(self, system: str, user: str) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    def _extract_text(self, data: dict[str, Any]) -> str:
        try:
            return str(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(
                f"Unexpected response shape: {str(data)[:300]}", retryable=True,
            ) from exc

    def _usage(
        self, data: dict[str, Any], *, system: str, user: str, text: str,
    ) -> ProviderResult:
        raw = data.get("usage") or {}
        estimated = not bool(raw)
        prompt = int(raw.get("prompt_tokens") or 0)
        completion = int(raw.get("completion_tokens") or 0)
        total = int(raw.get("total_tokens") or 0)
        if estimated:
            prompt = _estimate_tokens(system) + _estimate_tokens(user)
            completion = _estimate_tokens(text)
            total = prompt + completion
        elif not total:
            total = prompt + completion
        return ProviderResult(
            text=text,
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
            estimated_tokens=estimated,
        )

    def complete(
        self, system: str, user: str, *, max_tokens: int,
    ) -> ProviderResult:
        data = self._post(
            {
                "model": self.spec.model,
                "messages": self._messages(system, user),
                "temperature": self.spec.temperature,
                "max_tokens": max_tokens,
            }
        )
        text = self._extract_text(data)
        return self._usage(data, system=system, user=user, text=text)

    def complete_structured(
        self, system: str, user: str, model: type[T], *, max_tokens: int,
    ) -> tuple[T, ProviderResult]:
        schema = model.model_json_schema()
        schema.pop("title", None)
        instruction = (
            system
            + "\n\nRespond with a JSON object matching EXACTLY this JSON "
            "schema:\n"
            + json.dumps(schema, ensure_ascii=False, indent=2)
        )
        data = self._post(
            {
                "model": self.spec.model,
                "messages": self._messages(instruction, user),
                "temperature": self.spec.temperature,
                "max_tokens": max_tokens,
            }
        )
        text = self._extract_text(data)
        try:
            value = model.model_validate(_parse_json_payload(text))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise LLMError(
                f"structured output failed validation: {exc}", retryable=True,
            ) from exc
        return value, self._usage(
            data, system=instruction, user=user, text=text,
        )


class OfflineProvider:
    """Deterministic offline backend exposed as a gateway model."""

    def __init__(self, spec: ModelSpec) -> None:
        self.spec = spec
        from src.core.llm_client import _OfflineBackend

        self._backend = _OfflineBackend()

    def complete(
        self, system: str, user: str, *, max_tokens: int,
    ) -> ProviderResult:
        text = self._backend.complete(system, user)
        return ProviderResult(
            text=text,
            prompt_tokens=_estimate_tokens(system) + _estimate_tokens(user),
            completion_tokens=_estimate_tokens(text),
            total_tokens=(
                _estimate_tokens(system)
                + _estimate_tokens(user)
                + _estimate_tokens(text)
            ),
            estimated_tokens=True,
        )

    def complete_structured(
        self, system: str, user: str, model: type[T], *, max_tokens: int,
    ) -> tuple[T, ProviderResult]:
        value = self._backend.complete_structured(system, user, model)
        text = value.model_dump_json()
        usage = self.complete(system, user, max_tokens=max_tokens)
        return value, ProviderResult(
            text=text,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            estimated_tokens=True,
        )


def _default_provider(spec: ModelSpec) -> ModelProvider:
    if spec.provider == "offline" or not spec.base_url:
        return OfflineProvider(spec)
    return OpenAICompatibleProvider(spec)


# ---------------------------------------------------------------------------
# Gateway
# ---------------------------------------------------------------------------


class ModelGateway:
    """Route a call to an ordered model chain, with budget and usage."""

    def __init__(
        self,
        specs: list[ModelSpec],
        *,
        routes: dict[str, Any] | None = None,
        default_route: list[str] | None = None,
        budget: BudgetPolicy | None = None,
        ledger: UsageLedger | None = None,
        provider_factory: Any | None = None,
        clock: Any = time.perf_counter,
    ) -> None:
        if not specs:
            raise LLMError("model gateway requires at least one model spec")
        self._specs: dict[str, ModelSpec] = {s.name: s for s in specs}
        if len(self._specs) != len(specs):
            raise LLMError("duplicate model names in gateway catalog")
        self._routes: dict[str, Any] = dict(routes or {})
        self._budget = budget or BudgetPolicy()
        self._ledger = ledger or UsageLedger()
        self._provider_factory = provider_factory or _default_provider
        self._providers: dict[str, ModelProvider] = {}
        self._clock = clock
        if default_route is not None:
            self._default_route = list(default_route)
        elif "default" in self._routes:
            self._default_route = self._expand(self._routes["default"])
        else:
            enabled = [s.name for s in specs if s.enabled]
            self._default_route = enabled[:1] or [specs[0].name]

    # -- introspection ------------------------------------------------------

    @property
    def ledger(self) -> UsageLedger:
        return self._ledger

    @property
    def offline(self) -> bool:
        return all(
            self._specs[name].provider == "offline"
            or not self._specs[name].base_url
            for name in self._default_route
        )

    def model_names(self) -> list[str]:
        return list(self._specs)

    def resolve_route(
        self,
        *,
        task: str | None = None,
        node: str | None = None,
        model: str | None = None,
    ) -> list[ModelSpec]:
        if model:
            spec = self._specs.get(model)
            if spec is None:
                raise LLMError(
                    f"unknown model {model!r}; known: {sorted(self._specs)}",
                    retryable=False,
                )
            return [spec]
        keys: list[str] = []
        if node:
            keys.extend([node, f"node:{node}"])
        if task:
            keys.extend([task, f"task:{task}"])
        keys.append("default")
        for key in keys:
            if key in self._routes:
                return [self._specs[name] for name in self._expand(self._routes[key])]
        return [self._specs[name] for name in self._default_route]

    def _expand(self, value: Any) -> list[str]:
        names = [value] if isinstance(value, str) else list(value or [])
        expanded: list[str] = []
        for name in names:
            if name not in self._specs:
                raise LLMError(
                    f"route references unknown model {name!r}; "
                    f"known: {sorted(self._specs)}",
                    retryable=False,
                )
            expanded.append(name)
        if not expanded:
            raise LLMError("empty model route", retryable=False)
        return expanded

    # -- budgeting ----------------------------------------------------------

    def _cost(
        self, spec: ModelSpec, prompt_tokens: int, completion_tokens: int,
    ) -> float:
        return (
            prompt_tokens / 1_000_000 * spec.input_cost_per_1m
            + completion_tokens / 1_000_000 * spec.output_cost_per_1m
        )

    def _prepare_max_tokens(
        self,
        spec: ModelSpec,
        system: str,
        user: str,
        *,
        requested: int | None,
        task: str | None,
    ) -> int:
        prompt_estimate = _estimate_tokens(system) + _estimate_tokens(user)
        max_tokens = int(requested or spec.max_tokens)
        if self._budget.max_tokens_per_call > 0:
            remaining = self._budget.max_tokens_per_call - prompt_estimate
            if remaining <= 0:
                raise BudgetExceededError(
                    "prompt already exceeds max_tokens_per_call",
                    details={
                        "model": spec.name,
                        "prompt_tokens_estimate": prompt_estimate,
                        "max_tokens_per_call": self._budget.max_tokens_per_call,
                    },
                )
            max_tokens = min(max_tokens, remaining)
        if self._budget.max_cost_usd_per_task > 0 and task:
            spent = self._ledger.task_totals(task)["cost_usd"]
            projected = self._cost(spec, prompt_estimate, max_tokens)
            if spent + projected > self._budget.max_cost_usd_per_task:
                raise BudgetExceededError(
                    "task cost budget would be exceeded",
                    details={
                        "task": task,
                        "spent_usd": round(spent, 8),
                        "projected_usd": round(projected, 8),
                        "max_cost_usd_per_task": self._budget.max_cost_usd_per_task,
                    },
                )
        return max_tokens

    # -- execution ----------------------------------------------------------

    def _provider(self, spec: ModelSpec) -> ModelProvider:
        provider = self._providers.get(spec.name)
        if provider is None:
            provider = self._provider_factory(spec)
            self._providers[spec.name] = provider
        return provider

    def _record(
        self,
        spec: ModelSpec,
        provider_result: ProviderResult,
        *,
        task: str | None,
        node: str | None,
        latency_ms: float,
        attempts: int,
        fallback_from: str | None,
    ) -> Usage:
        usage = Usage(
            task=task,
            model=spec.name,
            provider=spec.provider,
            prompt_tokens=provider_result.prompt_tokens,
            completion_tokens=provider_result.completion_tokens,
            total_tokens=provider_result.total_tokens,
            cost_usd=self._cost(
                spec,
                provider_result.prompt_tokens,
                provider_result.completion_tokens,
            ),
            latency_ms=latency_ms,
            attempts=attempts,
            fallback_from=fallback_from,
            node=node,
            offline=(
                spec.provider == "offline" or not spec.base_url
            ),
            estimated_tokens=provider_result.estimated_tokens,
        )
        self._ledger.record(usage)
        return usage

    def generate(
        self,
        system: str,
        user: str,
        *,
        task: str | None = None,
        node: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> GatewayResult:
        return self._run(
            "complete",
            system,
            user,
            None,
            task=task,
            node=node,
            model=model,
            max_tokens=max_tokens,
        )

    def generate_structured(
        self,
        system: str,
        user: str,
        model_cls: type[T],
        *,
        task: str | None = None,
        node: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
    ) -> GatewayResult:
        return self._run(
            "complete_structured",
            system,
            user,
            model_cls,
            task=task,
            node=node,
            model=model,
            max_tokens=max_tokens,
        )

    def _run(
        self,
        method: str,
        system: str,
        user: str,
        model_cls: type[T] | None,
        *,
        task: str | None,
        node: str | None,
        model: str | None,
        max_tokens: int | None,
    ) -> GatewayResult:
        task = task or get_model_task()
        chain = self.resolve_route(task=task, node=node, model=model)
        errors: list[str] = []
        fallback_from: str | None = None
        for index, spec in enumerate(chain):
            if not spec.enabled:
                errors.append(f"{spec.name}: disabled")
                fallback_from = fallback_from or spec.name
                continue
            attempts = max(1, spec.max_retries + 1)
            provider = self._provider(spec)
            for attempt in range(1, attempts + 1):
                started = self._clock()
                try:
                    budget_tokens = self._prepare_max_tokens(
                        spec, system, user,
                        requested=max_tokens, task=task,
                    )
                    if method == "complete_structured":
                        assert model_cls is not None
                        value, provider_result = provider.complete_structured(
                            system, user, model_cls, max_tokens=budget_tokens,
                        )
                    else:
                        value = None
                        provider_result = provider.complete(
                            system, user, max_tokens=budget_tokens,
                        )
                except BudgetExceededError:
                    raise
                except LLMError as exc:
                    errors.append(
                        f"{spec.name} attempt {attempt}: {exc}"
                    )
                    logger.warning(
                        "model %s attempt %s failed: %s", spec.name, attempt, exc,
                    )
                    if not exc.retryable:
                        break
                    continue
                except Exception as exc:  # noqa: BLE001 - provider isolation
                    errors.append(
                        f"{spec.name} attempt {attempt}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                    logger.warning(
                        "model %s attempt %s crashed: %s", spec.name, attempt, exc,
                    )
                    continue
                elapsed_ms = (self._clock() - started) * 1000.0
                usage = self._record(
                    spec,
                    provider_result,
                    task=task,
                    node=node,
                    latency_ms=elapsed_ms,
                    attempts=attempt,
                    fallback_from=(
                        fallback_from if index > 0 else None
                    ),
                )
                return GatewayResult(
                    text=provider_result.text,
                    usage=usage,
                    value=value,
                )
            if index + 1 < len(chain):
                fallback_from = fallback_from or spec.name
                logger.warning(
                    "falling back from model %s to %s",
                    spec.name, chain[index + 1].name,
                )
        raise LLMError(
            "all models failed: " + "; ".join(errors[-6:]),
            retryable=True,
            details={"chain": [s.name for s in chain]},
        )


def build_gateway_from_settings(
    llm_settings: Any, *, ledger: UsageLedger | None = None,
) -> ModelGateway:
    """Build a gateway from :class:`LLMSettings` (duck-typed)."""
    raw_models = list(getattr(llm_settings, "models", None) or [])
    specs: list[ModelSpec] = []
    for raw in raw_models:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        specs.append(ModelSpec.from_dict(raw, default_name=name))
    if not specs:
        specs = [
            ModelSpec(
                name="default",
                provider=str(getattr(llm_settings, "provider", "qwen")),
                base_url=str(getattr(llm_settings, "base_url", "")),
                model=str(getattr(llm_settings, "model", "") or "default"),
                temperature=float(getattr(llm_settings, "temperature", 0.2)),
                max_tokens=int(getattr(llm_settings, "max_tokens", 2048)),
                timeout_seconds=float(
                    getattr(llm_settings, "timeout_seconds", 60)
                ),
                max_retries=int(getattr(llm_settings, "max_retries", 2)),
            )
        ]
    routes = dict(getattr(llm_settings, "routes", None) or {})
    if "default" not in routes:
        routes["default"] = [specs[0].name]
    budget = BudgetPolicy(
        max_tokens_per_call=int(
            getattr(llm_settings, "max_tokens_per_call", 0)
        ),
        max_cost_usd_per_task=float(
            getattr(llm_settings, "max_cost_usd_per_task", 0.0)
        ),
    )
    return ModelGateway(specs, routes=routes, budget=budget, ledger=ledger)


# ---------------------------------------------------------------------------
# Per-task usage scope
# ---------------------------------------------------------------------------

_task_key_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "eae_model_task_key", default=None,
)


def set_model_task(task: str | None) -> contextvars.Token[str | None]:
    return _task_key_var.set(task)


def reset_model_task(token: contextvars.Token[str | None]) -> None:
    _task_key_var.reset(token)


def get_model_task() -> str | None:
    return _task_key_var.get()


__all__ = [
    "BudgetPolicy",
    "GatewayResult",
    "ModelGateway",
    "ModelProvider",
    "ModelSpec",
    "OfflineProvider",
    "OpenAICompatibleProvider",
    "ProviderResult",
    "Usage",
    "UsageLedger",
    "build_gateway_from_settings",
    "get_model_task",
    "reset_model_task",
    "set_model_task",
]
