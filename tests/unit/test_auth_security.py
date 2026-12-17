"""Phase 1.6 auth / RBAC unit tests.

Covers the stdlib password / token primitives, the ``EAE_AUTH_MODE``
enforcement matrix and the new ``/api/auth`` routes.  No database is touched:
service calls are monkeypatched, so the suite stays hermetic.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from src.auth import security
from src.auth.dependencies import (
    bearer_token,
    require_authenticated,
    require_permission,
    require_user,
)
from src.core.config_loader import AuthSettings, get_settings

_USER = {
    "id": "user-1",
    "username": "alice",
    "email": "alice@example.com",
    "display_name": "Alice",
    "department_id": None,
    "status": "active",
    "is_superuser": False,
    "roles": ["auditor"],
    "permissions": ["tasks:read", "reports:read", "audit:read"],
}


class TestPasswordHashing:
    def test_roundtrip_and_rejection(self) -> None:
        stored = security.hash_password("correct horse battery staple")
        assert stored.startswith("scrypt$")
        assert "correct horse" not in stored
        assert security.verify_password("correct horse battery staple", stored)
        assert not security.verify_password("wrong", stored)

    def test_salt_is_random(self) -> None:
        assert security.hash_password("same") != security.hash_password("same")

    def test_malformed_digest_is_rejected(self) -> None:
        assert not security.verify_password("x", "not-a-digest")
        assert not security.verify_password("x", "bcrypt$1$2$3$4$5")

    def test_tokens_are_unique_and_hash_stable(self) -> None:
        first, second = security.new_token(), security.new_token()
        assert first != second
        assert security.hash_token(first) == security.hash_token(first)
        assert len(security.hash_token(first)) == 64
        assert security.hash_token(first) != security.hash_token(second)


class TestAuthSettings:
    def test_defaults_to_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("EAE_AUTH_MODE", raising=False)
        assert get_settings().auth.mode == "off"
        assert get_settings().auth.enabled is False

    @pytest.mark.parametrize("mode", ["optional", "required"])
    def test_env_overrides_mode(
        self, monkeypatch: pytest.MonkeyPatch, mode: str,
    ) -> None:
        monkeypatch.setenv("EAE_AUTH_MODE", mode)
        assert get_settings().auth.mode == mode
        assert get_settings().auth.enabled is True

    def test_invalid_mode_falls_back_to_off(self) -> None:
        assert AuthSettings.from_dict({"mode": "bogus"}).mode == "off"

    def test_ttl_is_parsed(self) -> None:
        assert AuthSettings.from_dict({"access_ttl_minutes": "15"}).access_ttl_minutes == 15
        assert AuthSettings.from_dict({}).access_ttl_minutes == 60


class TestBearerParsing:
    @pytest.mark.parametrize(
        ("header", "expected"),
        [
            (None, None),
            ("", None),
            ("Basic abc", None),
            ("Bearer", None),
            ("Bearer   ", None),
            ("Bearer abc", "abc"),
            ("bearer abc", "abc"),
        ],
    )
    def test_extract(self, header: str | None, expected: str | None) -> None:
        assert bearer_token(header) == expected


class TestDependencies:
    def test_required_mode_rejects_anonymous(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("EAE_AUTH_MODE", "required")
        with pytest.raises(Exception) as excinfo:
            require_authenticated(None)
        assert getattr(excinfo.value, "status_code", None) == 401

    def test_optional_mode_allows_anonymous(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("EAE_AUTH_MODE", "optional")
        assert require_authenticated(None) is None

    def test_require_user_always_rejects_anonymous(self) -> None:
        with pytest.raises(Exception) as excinfo:
            require_user(None)
        assert getattr(excinfo.value, "status_code", None) == 401

    def test_permission_denied_for_authenticated_user(self) -> None:
        dependency = require_permission("admin:users")
        with pytest.raises(Exception) as excinfo:
            dependency(_USER)
        assert getattr(excinfo.value, "status_code", None) == 403

    def test_permission_allowed_for_authenticated_user(self) -> None:
        assert require_permission("audit:read")(_USER) == _USER

    def test_superuser_bypasses_permission(self) -> None:
        superuser = {**_USER, "is_superuser": True, "permissions": []}
        assert require_permission("admin:users")(superuser) == superuser

    def test_required_mode_permission_checks_anonymous_first(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EAE_AUTH_MODE", "required")
        with pytest.raises(Exception) as excinfo:
            require_permission("audit:read")(None)
        assert getattr(excinfo.value, "status_code", None) == 401


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
    monkeypatch.setenv("EAE_AUTH_MODE", "off")
    import src.api.main as main_module

    monkeypatch.setattr(main_module, "_create_employee", lambda: object())
    with TestClient(main_module.create_app()) as test_client:
        yield test_client


class TestAuthRoutes:
    def test_login_returns_token_and_user(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import auth as auth_route

        monkeypatch.setattr(auth_route.service, "authenticate", lambda u, p: dict(_USER))
        monkeypatch.setattr(
            auth_route.service, "create_session",
            lambda user_id, ttl: ("tok-123", datetime.now(UTC) + timedelta(minutes=ttl)),
        )

        response = client.post(
            "/api/auth/login",
            json={"username": "alice", "password": "secret"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["access_token"] == "tok-123"
        assert body["token_type"] == "bearer"
        assert body["user"]["username"] == "alice"
        assert body["user"]["permissions"] == _USER["permissions"]
        assert body["expires_at"].endswith("Z")

    def test_login_rejects_bad_credentials(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import auth as auth_route

        monkeypatch.setattr(auth_route.service, "authenticate", lambda u, p: None)
        response = client.post(
            "/api/auth/login", json={"username": "alice", "password": "bad"},
        )
        assert response.status_code == 401

    def test_login_reports_database_unavailable(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import auth as auth_route

        def _boom(username: str, password: str):
            raise RuntimeError("database down")

        monkeypatch.setattr(auth_route.service, "authenticate", _boom)
        response = client.post(
            "/api/auth/login", json={"username": "alice", "password": "x"},
        )
        assert response.status_code == 503

    def test_me_requires_token(self, client: TestClient) -> None:
        assert client.get("/api/auth/me").status_code == 401

    def test_me_returns_current_user(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "src.auth.service.resolve_token", lambda token: dict(_USER),
        )
        response = client.get(
            "/api/auth/me", headers={"Authorization": "Bearer tok-123"},
        )
        assert response.status_code == 200
        assert response.json()["username"] == "alice"

    def test_me_rejects_invalid_token(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("src.auth.service.resolve_token", lambda token: None)
        response = client.get(
            "/api/auth/me", headers={"Authorization": "Bearer bad"},
        )
        assert response.status_code == 401

    def test_refresh_rotates_token(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import auth as auth_route

        monkeypatch.setattr(
            auth_route.service, "refresh_session",
            lambda token, ttl: (
                "tok-new", dict(_USER),
                datetime.now(UTC) + timedelta(minutes=ttl),
            ),
        )
        response = client.post(
            "/api/auth/refresh", headers={"Authorization": "Bearer tok-old"},
        )
        assert response.status_code == 200
        assert response.json()["access_token"] == "tok-new"

    def test_refresh_rejects_missing_or_invalid_token(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import auth as auth_route

        assert client.post("/api/auth/refresh").status_code == 401
        monkeypatch.setattr(
            auth_route.service, "refresh_session", lambda token, ttl: None,
        )
        response = client.post(
            "/api/auth/refresh", headers={"Authorization": "Bearer bad"},
        )
        assert response.status_code == 401

    def test_logout_revokes_token(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import auth as auth_route

        monkeypatch.setattr(
            "src.auth.service.resolve_token", lambda token: dict(_USER),
        )
        monkeypatch.setattr(auth_route.service, "revoke_token", lambda token: True)
        response = client.post(
            "/api/auth/logout", headers={"Authorization": "Bearer tok-123"},
        )
        assert response.status_code == 200
        assert response.json() == {"revoked": True}

    def test_logout_requires_token(self, client: TestClient) -> None:
        assert client.post("/api/auth/logout").status_code == 401


class TestEnforcementModes:
    def test_off_mode_keeps_existing_api_open(self, client: TestClient) -> None:
        assert client.get("/api/tasks").status_code == 200
        assert client.get("/api/audit").status_code == 200

    def test_required_mode_rejects_anonymous_api_but_not_health(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EAE_AUTH_MODE", "required")
        import src.api.main as main_module

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        with TestClient(main_module.create_app()) as test_client:
            assert test_client.get("/api/tasks").status_code == 401
            assert test_client.get("/api/audit").status_code == 401
            assert test_client.get("/openapi.json").status_code == 200

    def test_optional_mode_keeps_anonymous_access(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EAE_AUTH_MODE", "optional")
        import src.api.main as main_module

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        with TestClient(main_module.create_app()) as test_client:
            assert test_client.get("/api/tasks").status_code == 200

    def test_audit_requires_permission_when_authenticated(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EAE_AUTH_MODE", "optional")
        import src.api.main as main_module

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        monkeypatch.setattr(
            "src.auth.service.resolve_token",
            lambda token: {**_USER, "permissions": ["tasks:read"]},
        )
        with TestClient(main_module.create_app()) as test_client:
            response = test_client.get(
                "/api/audit", headers={"Authorization": "Bearer tok-123"},
            )
            assert response.status_code == 403

    def test_audit_allows_audit_read_permission(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EAE_AUTH_MODE", "optional")
        import src.api.main as main_module

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        monkeypatch.setattr(
            "src.auth.service.resolve_token", lambda token: dict(_USER),
        )
        with TestClient(main_module.create_app()) as test_client:
            response = test_client.get(
                "/api/audit", headers={"Authorization": "Bearer tok-123"},
            )
            assert response.status_code == 200


class TestAuthStatusEndpoint:
    """Phase 7.3: the SPA needs a public probe to pick login vs open demo."""

    def test_off_mode_reports_open_and_anonymous(
        self, client: TestClient,
    ) -> None:
        response = client.get("/api/auth/status")
        assert response.status_code == 200
        body = response.json()
        assert body["mode"] == "off"
        assert body["required"] is False
        assert body["authenticated"] is False
        assert body["user"] is None

    def test_required_mode_is_still_public_and_flags_login(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EAE_AUTH_MODE", "required")
        import src.api.main as main_module

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        with TestClient(main_module.create_app()) as test_client:
            response = test_client.get("/api/auth/status")
            assert response.status_code == 200
            body = response.json()
            assert body["mode"] == "required"
            assert body["required"] is True
            assert body["authenticated"] is False
            assert body["user"] is None

    def test_token_populates_the_caller_projection(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            "src.auth.service.resolve_token", lambda token: dict(_USER),
        )
        response = client.get(
            "/api/auth/status",
            headers={"Authorization": "Bearer tok-123"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["authenticated"] is True
        assert body["user"]["username"] == "alice"
        assert body["user"]["roles"] == ["auditor"]


class TestSeedApprover:
    """Phase 7.3: four-eyes needs a second identity in the one-command demo."""

    def test_approver_pair_seeds_an_employee_account(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.auth import seed as seed_module

        created: list[tuple[str, list[str], str | None]] = []

        def _ensure(username, password, **kwargs):
            created.append(
                (username, kwargs.get("roles") or [], kwargs.get("department_code")),
            )
            return {"username": username}

        monkeypatch.setattr(
            seed_module, "seed_defaults",
            lambda **kwargs: {
                "permissions": 5, "roles": 3, "admin_created": False,
            },
        )
        monkeypatch.setattr(seed_module, "ensure_user", _ensure)
        monkeypatch.setenv("EAE_APPROVER_USERNAME", "boss")
        monkeypatch.setenv("EAE_APPROVER_PASSWORD", "secret")
        monkeypatch.delenv("EAE_ADMIN_USERNAME", raising=False)
        monkeypatch.delenv("EAE_ADMIN_PASSWORD", raising=False)

        assert seed_module.main() == 0
        # The approver shares the seed admin's department so four-eyes works
        # without disabling department isolation.
        assert created == [("boss", ["employee"], "default")]

    def test_half_configured_approver_is_skipped(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.auth import seed as seed_module

        created: list[str] = []

        def _ensure(username, password, **kwargs):
            created.append(username)
            return {"username": username}

        monkeypatch.setattr(
            seed_module, "seed_defaults",
            lambda **kwargs: {
                "permissions": 5, "roles": 3, "admin_created": False,
            },
        )
        monkeypatch.setattr(seed_module, "ensure_user", _ensure)
        monkeypatch.setenv("EAE_APPROVER_USERNAME", "boss")
        monkeypatch.delenv("EAE_APPROVER_PASSWORD", raising=False)
        monkeypatch.delenv("EAE_ADMIN_USERNAME", raising=False)
        monkeypatch.delenv("EAE_ADMIN_PASSWORD", raising=False)

        assert seed_module.main() == 0
        assert created == []

    def test_admin_and_approver_can_coexist(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.auth import seed as seed_module

        created: list[tuple[str, list[str], str | None]] = []

        def _ensure(username, password, **kwargs):
            created.append(
                (username, kwargs.get("roles") or [], kwargs.get("department_code")),
            )
            return {"username": username}

        monkeypatch.setattr(
            seed_module, "seed_defaults",
            lambda **kwargs: {
                "permissions": 5, "roles": 3, "admin_created": True,
            },
        )
        monkeypatch.setattr(seed_module, "ensure_user", _ensure)
        monkeypatch.setenv("EAE_ADMIN_USERNAME", "admin")
        monkeypatch.setenv("EAE_ADMIN_PASSWORD", "secret")
        monkeypatch.setenv("EAE_APPROVER_USERNAME", "boss")
        monkeypatch.setenv("EAE_APPROVER_PASSWORD", "secret")

        assert seed_module.main() == 0
        # The approver shares the seed admin's department so four-eyes works
        # without disabling department isolation.
        assert created == [("boss", ["employee"], "default")]
