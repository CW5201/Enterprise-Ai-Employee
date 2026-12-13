"""Phase 6.4 API rate limiting: token bucket, policy, middleware, headers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.api.rate_limit import (
    RateLimiter,
    RateLimitMiddleware,
    RateLimitPolicy,
    _caller_key,
    _path_allowed,
    install_rate_limit,
    policy_from_settings,
)
from src.core.config_loader import RateLimitSettings


def _policy(**overrides: object) -> RateLimitPolicy:
    values: dict[str, object] = {
        "enabled": True,
        "requests": 2,
        "window_seconds": 60.0,
        "burst": 0,
    }
    values.update(overrides)
    return RateLimitPolicy(**values)  # type: ignore[arg-type]


@pytest.mark.unit
class TestRateLimitPolicy:
    def test_defaults_are_disabled(self) -> None:
        policy = RateLimitPolicy()
        assert policy.enabled is False
        assert policy.capacity == 120

    def test_policy_from_settings_parses_strings(self) -> None:
        settings = SimpleNamespace(
            rate_limit=RateLimitSettings.from_dict({
                "enabled": "true",
                "requests": "10",
                "window_seconds": "30",
                "burst": "20",
                "key_by": "IP",
                "include_paths": "/api/chat,/api/tasks",
                "exclude_paths": "/health,/api/auth",
                "trust_forwarded_for": "1",
            })
        )
        policy = policy_from_settings(settings)
        assert policy.enabled is True
        assert policy.requests == 10
        assert policy.window_seconds == 30.0
        assert policy.capacity == 20
        assert policy.key_by == "ip"
        assert policy.include_paths == ("/api/chat", "/api/tasks")
        assert policy.exclude_paths == ("/health", "/api/auth")
        assert policy.trust_forwarded_for is True

    def test_burst_defaults_to_requests_and_never_drops_below_it(self) -> None:
        assert _policy(requests=5, burst=0).capacity == 5
        assert _policy(requests=5, burst=2).capacity == 5
        assert _policy(requests=5, burst=9).capacity == 9

    def test_path_matching_uses_prefixes_and_exclusions(self) -> None:
        policy = _policy(include_paths=("/api",), exclude_paths=("/health",))
        assert _path_allowed(policy, "/api/chat") is True
        assert _path_allowed(policy, "/health") is False
        assert _path_allowed(policy, "/static") is False
        assert _path_allowed(_policy(enabled=False), "/api/chat") is False

    def test_caller_key_prefers_the_bearer_token(self) -> None:
        scope = {
            "type": "http",
            "path": "/api/chat",
            "method": "GET",
            "headers": [(b"authorization", b"Bearer super-secret")],
            "client": ("10.0.0.1", 1234),
        }
        token_key = _caller_key(_policy(), scope)  # type: ignore[arg-type]
        ip_key = _caller_key(_policy(key_by="ip"), scope)  # type: ignore[arg-type]
        assert token_key.startswith("tok:")
        assert ip_key == "ip:10.0.0.1"
        assert token_key != ip_key

    def test_caller_key_uses_forwarded_for_only_when_trusted(self) -> None:
        scope = {
            "type": "http",
            "path": "/api/chat",
            "method": "GET",
            "headers": [(b"x-forwarded-for", b"203.0.113.9, 10.0.0.1")],
            "client": ("10.0.0.1", 1234),
        }
        assert _caller_key(_policy(key_by="ip"), scope) == "ip:10.0.0.1"  # type: ignore[arg-type]
        trusted = _policy(key_by="ip", trust_forwarded_for=True)
        assert _caller_key(trusted, scope) == "ip:203.0.113.9"  # type: ignore[arg-type]


@pytest.mark.unit
class TestTokenBucket:
    def test_requests_are_allowed_until_the_bucket_is_empty(self) -> None:
        limiter = RateLimiter(_policy(requests=2))
        assert limiter.check("k", now=0.0).allowed is True
        second = limiter.check("k", now=0.0)
        assert second.allowed is True
        assert second.remaining == 0

        denied = limiter.check("k", now=0.0)
        assert denied.allowed is False
        assert denied.retry_after == pytest.approx(30.0)
        assert denied.limit == 2

    def test_tokens_refill_over_the_window(self) -> None:
        limiter = RateLimiter(_policy(requests=1, window_seconds=60.0))
        assert limiter.check("k", now=0.0).allowed is True
        assert limiter.check("k", now=10.0).allowed is False
        # One token needs 60 s at 1/60 per second.
        assert limiter.check("k", now=60.0).allowed is True

    def test_keys_have_independent_buckets(self) -> None:
        limiter = RateLimiter(_policy(requests=1))
        assert limiter.check("a", now=0.0).allowed is True
        assert limiter.check("a", now=0.0).allowed is False
        assert limiter.check("b", now=0.0).allowed is True

    def test_reset_clears_all_buckets(self) -> None:
        limiter = RateLimiter(_policy(requests=1))
        assert limiter.check("a", now=0.0).allowed is True
        assert limiter.check("a", now=0.0).allowed is False
        limiter.reset()
        assert limiter.check("a", now=0.0).allowed is True


def _client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
    monkeypatch.setenv("AUDIT_STORE_BACKEND", "memory")
    from src.api.main import create_app
    from src.api.routes import audit as audit_route

    audit_route._audit_logs.clear()
    audit_route._audit_seq = 0
    return TestClient(create_app())


@pytest.mark.unit
class TestRateLimitMiddleware:
    def test_disabled_policy_does_not_register_middleware(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("RATE_LIMIT_ENABLED", raising=False)
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        from src.api.main import create_app

        app = create_app()
        assert not any(
            item.cls is RateLimitMiddleware for item in app.user_middleware
        )

    def test_enabled_policy_registers_middleware(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        from src.api.main import create_app

        app = create_app()
        assert any(item.cls is RateLimitMiddleware for item in app.user_middleware)

    def test_install_rate_limit_reports_policy(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("RATE_LIMIT_REQUESTS", "7")
        from fastapi import FastAPI

        app = FastAPI()
        policy = install_rate_limit(app)
        assert policy.enabled is True
        assert policy.requests == 7

    def test_requests_are_limited_with_retry_after(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("RATE_LIMIT_REQUESTS", "2")
        monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")
        client = _client(monkeypatch)

        first = client.get("/api/audit")
        assert first.status_code == 200
        assert first.headers["x-ratelimit-limit"] == "2"
        assert first.headers["x-ratelimit-remaining"] == "1"

        assert client.get("/api/audit").status_code == 200
        rejected = client.get("/api/audit")
        assert rejected.status_code == 429
        assert rejected.json()["detail"] == "rate limit exceeded"
        assert int(rejected.headers["Retry-After"]) >= 1
        assert rejected.headers["x-ratelimit-remaining"] == "0"

    def test_excluded_paths_are_not_limited(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("RATE_LIMIT_REQUESTS", "1")
        client = _client(monkeypatch)

        for _ in range(3):
            assert client.get("/docs").status_code == 200
        assert client.get("/api/audit").status_code == 200

    def test_preflight_requests_are_not_counted(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("RATE_LIMIT_REQUESTS", "1")
        client = _client(monkeypatch)

        assert client.request("OPTIONS", "/api/audit").status_code in (200, 405)
        assert client.get("/api/audit").status_code == 200
        assert client.get("/api/audit").status_code == 429

    def test_bearer_tokens_get_independent_buckets(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("RATE_LIMIT_REQUESTS", "1")
        client = _client(monkeypatch)

        alice = {"Authorization": "Bearer alice-token"}
        bob = {"Authorization": "Bearer bob-token"}
        assert client.get("/api/audit", headers=alice).status_code == 200
        assert client.get("/api/audit", headers=alice).status_code == 429
        assert client.get("/api/audit", headers=bob).status_code == 200

    def test_ip_mode_ignores_the_token(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("RATE_LIMIT_REQUESTS", "1")
        monkeypatch.setenv("RATE_LIMIT_KEY_BY", "ip")
        client = _client(monkeypatch)

        assert client.get(
            "/api/audit", headers={"Authorization": "Bearer a"},
        ).status_code == 200
        assert client.get(
            "/api/audit", headers={"Authorization": "Bearer b"},
        ).status_code == 429


@pytest.mark.unit
class TestRateLimitEnvironment:
    def test_no_config_keeps_rate_limiting_off(self) -> None:
        settings = SimpleNamespace(rate_limit=RateLimitSettings())
        assert settings.rate_limit.enabled is False
        assert policy_from_settings(settings).enabled is False
