"""Phase 5.1 Model Gateway unit tests."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from src.core.config_loader import LLMSettings
from src.core.exceptions import BudgetExceededError, LLMError
from src.core.llm_client import LLMClient
from src.core.model_gateway import (
    BudgetPolicy,
    ModelGateway,
    ModelSpec,
    ProviderResult,
    UsageLedger,
    build_gateway_from_settings,
    get_model_task,
    reset_model_task,
    set_model_task,
)


class _Out(BaseModel):
    text: str


class _FakeProvider:
    """Scripted provider: returns a result, raises, or counts calls."""

    def __init__(
        self,
        spec: ModelSpec,
        outcomes: list[Any] | None = None,
    ) -> None:
        self.spec = spec
        self.outcomes = list(outcomes or ["ok"])
        self.calls = 0
        self.max_tokens_seen: list[int] = []

    def _next(self) -> Any:
        outcome = self.outcomes[min(self.calls, len(self.outcomes) - 1)]
        self.calls += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def complete(
        self, system: str, user: str, *, max_tokens: int,
    ) -> ProviderResult:
        self.max_tokens_seen.append(max_tokens)
        text = self._next()
        return ProviderResult(
            text=str(text), prompt_tokens=1000, completion_tokens=500,
            total_tokens=1500,
        )

    def complete_structured(
        self, system: str, user: str, model: type[BaseModel], *, max_tokens: int,
    ) -> tuple[BaseModel, ProviderResult]:
        self.max_tokens_seen.append(max_tokens)
        value = model.model_validate({"text": str(self._next())})
        return value, ProviderResult(
            text=value.model_dump_json(), prompt_tokens=1000,
            completion_tokens=500, total_tokens=1500,
        )


def _gateway(
    *,
    specs: list[ModelSpec] | None = None,
    routes: dict[str, Any] | None = None,
    budget: BudgetPolicy | None = None,
    outcomes: dict[str, list[Any]] | None = None,
) -> tuple[ModelGateway, dict[str, _FakeProvider], UsageLedger]:
    specs = specs or [ModelSpec(name="primary", model="primary")]
    outcomes = outcomes or {}
    providers: dict[str, _FakeProvider] = {}

    def factory(spec: ModelSpec) -> _FakeProvider:
        provider = _FakeProvider(spec, outcomes.get(spec.name))
        providers[spec.name] = provider
        return provider

    ledger = UsageLedger()
    gateway = ModelGateway(
        specs,
        routes=routes,
        budget=budget,
        ledger=ledger,
        provider_factory=factory,
    )
    return gateway, providers, ledger


class TestRouting:
    def test_node_route_wins_over_task_and_default(self) -> None:
        specs = [
            ModelSpec(name="a", model="a"),
            ModelSpec(name="b", model="b"),
            ModelSpec(name="c", model="c"),
        ]
        gateway = ModelGateway(
            specs,
            routes={
                "default": ["c"],
                "weekly": ["a"],
                "node:intent": ["b"],
            },
        )
        assert [s.name for s in gateway.resolve_route(node="intent")] == ["b"]
        assert [s.name for s in gateway.resolve_route(task="weekly")] == ["a"]
        assert [s.name for s in gateway.resolve_route()] == ["c"]

    def test_explicit_model_bypasses_routes(self) -> None:
        gateway = ModelGateway(
            [ModelSpec(name="a"), ModelSpec(name="b")],
            routes={"default": ["a"]},
        )
        assert [s.name for s in gateway.resolve_route(model="b")] == ["b"]

    def test_unknown_model_is_rejected(self) -> None:
        gateway = ModelGateway([ModelSpec(name="a")])
        with pytest.raises(LLMError):
            gateway.resolve_route(model="missing")
        with pytest.raises(LLMError):
            ModelGateway(
                [ModelSpec(name="a")], routes={"default": ["missing"]},
            ).resolve_route()


class TestExecution:
    def test_generate_records_usage_and_cost(self) -> None:
        spec = ModelSpec(
            name="priced",
            model="priced",
            input_cost_per_1m=1.0,
            output_cost_per_1m=2.0,
        )
        gateway, _, ledger = _gateway(specs=[spec])

        result = gateway.generate("system", "user", task="t1")

        assert result.text == "ok"
        assert result.usage.prompt_tokens == 1000
        assert result.usage.completion_tokens == 500
        assert result.usage.total_tokens == 1500
        assert result.usage.cost_usd == pytest.approx(0.002)
        assert result.usage.task == "t1"
        assert ledger.task_totals("t1")["calls"] == 1
        assert ledger.task_totals("other")["calls"] == 0

    def test_fallback_on_retryable_error(self) -> None:
        gateway, providers, ledger = _gateway(
            specs=[ModelSpec(name="primary", max_retries=0), ModelSpec(name="backup", max_retries=0)],
            routes={"default": ["primary", "backup"]},
            outcomes={
                "primary": [LLMError("429", retryable=True)],
                "backup": ["from-backup"],
            },
        )

        result = gateway.generate("s", "u")

        assert result.text == "from-backup"
        assert result.usage.model == "backup"
        assert result.usage.fallback_from == "primary"
        assert providers["primary"].calls == 1
        assert ledger.totals()["calls"] == 1

    def test_non_retryable_error_falls_through_to_backup(self) -> None:
        gateway, _, _ = _gateway(
            specs=[ModelSpec(name="primary"), ModelSpec(name="backup")],
            routes={"default": ["primary", "backup"]},
            outcomes={
                "primary": [LLMError("bad model", retryable=False)],
                "backup": ["ok"],
            },
        )
        assert gateway.generate("s", "u").text == "ok"

    def test_all_models_failing_raises_with_chain(self) -> None:
        gateway, _, _ = _gateway(
            specs=[ModelSpec(name="a", max_retries=0), ModelSpec(name="b", max_retries=0)],
            routes={"default": ["a", "b"]},
            outcomes={
                "a": [LLMError("a down")],
                "b": [LLMError("b down")],
            },
        )
        with pytest.raises(LLMError) as exc:
            gateway.generate("s", "u")
        assert exc.value.details["chain"] == ["a", "b"]

    def test_structured_returns_pydantic_value_and_text(self) -> None:
        gateway, _, _ = _gateway()
        result = gateway.generate_structured("s", "u", _Out)
        assert result.value == _Out(text="ok")
        assert result.text == '{"text":"ok"}'
        assert result.usage.total_tokens == 1500


class TestBudget:
    def test_token_budget_clamps_output_tokens(self) -> None:
        gateway, providers, _ = _gateway(
            specs=[ModelSpec(name="p", max_tokens=500)],
            budget=BudgetPolicy(max_tokens_per_call=100),
        )
        gateway.generate("s", "u")
        # prompt estimate for "s"+"u" is 2 tokens -> at most 98 output tokens.
        assert 1 <= providers["p"].max_tokens_seen[0] <= 100

    def test_prompt_over_budget_is_rejected(self) -> None:
        gateway, _, _ = _gateway(
            specs=[ModelSpec(name="p")],
            budget=BudgetPolicy(max_tokens_per_call=5),
        )
        with pytest.raises(BudgetExceededError):
            gateway.generate("x" * 200, "y" * 200)

    def test_task_cost_budget_is_enforced(self) -> None:
        gateway, _, _ = _gateway(
            specs=[ModelSpec(
                name="p",
                input_cost_per_1m=1000.0,
                output_cost_per_1m=1000.0,
            )],
            budget=BudgetPolicy(max_cost_usd_per_task=0.0001),
        )
        with pytest.raises(BudgetExceededError):
            gateway.generate("s", "u", task="t1")

    def test_task_cost_budget_allows_then_blocks(self) -> None:
        gateway, _, _ = _gateway(
            specs=[ModelSpec(
                name="p",
                input_cost_per_1m=1.0,
                output_cost_per_1m=1.0,
            )],
            budget=BudgetPolicy(max_cost_usd_per_task=0.01),
        )
        gateway.generate("s", "u", task="t1")  # ~0.0000015 USD
        # Force the ledger over the limit, then the next call is rejected.
        gateway.ledger.entries()[0].cost_usd = 1.0
        with pytest.raises(BudgetExceededError):
            gateway.generate("s", "u", task="t1")


class TestConfigAndScope:
    def test_settings_parse_gateway_fields(self) -> None:
        settings = LLMSettings.from_dict(
            {
                "provider": "openai",
                "models": [{"name": "m1", "model": "m1"}],
                "routes": {"default": ["m1"]},
                "gateway_enabled": True,
                "budget": {
                    "max_tokens_per_call": 123,
                    "max_cost_usd_per_task": 0.5,
                },
            }
        )
        assert settings.gateway_enabled is True
        assert settings.models[0]["name"] == "m1"
        assert settings.routes == {"default": ["m1"]}
        assert settings.max_tokens_per_call == 123
        assert settings.max_cost_usd_per_task == 0.5

    def test_build_from_empty_catalog_uses_default_spec(self) -> None:
        gateway = build_gateway_from_settings(
            LLMSettings(provider="qwen", model="qwen-max", base_url="http://x"),
        )
        chain = gateway.resolve_route()
        assert [s.name for s in chain] == ["default"]
        assert chain[0].model == "qwen-max"

    def test_model_task_contextvar(self) -> None:
        token = set_model_task("task-1")
        try:
            assert get_model_task() == "task-1"
        finally:
            reset_model_task(token)

    def test_offline_provider_end_to_end(self) -> None:
        gateway = ModelGateway(
            [ModelSpec(name="offline", provider="offline")],
            routes={"default": ["offline"]},
        )
        result = gateway.generate("intent", "hello")
        assert '"offline": true' in result.text
        assert result.usage.offline is True


class TestLLMClientDelegation:
    def test_client_keeps_interface_and_exposes_usage(self) -> None:
        gateway, _, _ = _gateway()
        client = LLMClient(gateway=gateway)

        assert client.uses_gateway is True
        assert client.generate("s", "u") == "ok"
        assert client.last_usage is not None
        assert client.last_usage.total_tokens == 1500

    def test_client_structured_returns_model(self) -> None:
        gateway, _, _ = _gateway()
        client = LLMClient(gateway=gateway)
        assert client.generate_structured("s", "u", _Out) == _Out(text="ok")

    def test_client_without_gateway_keeps_legacy_offline(self) -> None:
        client = LLMClient()
        assert client.uses_gateway is False
        # No LLM_BASE_URL in the unit-test environment -> offline backend.
        assert client.offline is True
