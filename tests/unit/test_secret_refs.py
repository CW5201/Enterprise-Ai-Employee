"""Phase 6.4 sensitive configuration references.

Covers the three schemes (``secret://env``, ``secret://file``, ``enc://``), the
config-loader integration, and the fail-fast behaviour that distinguishes a
reference from a ``${VAR:-}`` placeholder.
"""

from __future__ import annotations

import pytest
import yaml

from src.core.config_loader import _load_yaml, _resolve_env, get_settings
from src.core.exceptions import ConfigError
from src.core.secret_refs import (
    ENC_SCHEME,
    resolve_secret_reference,
)

pytestmark = pytest.mark.unit


class TestEnvReferences:
    def test_env_reference_is_resolved(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("EAE_TEST_SECRET", "s3cret-value")
        assert resolve_secret_reference("secret://env/EAE_TEST_SECRET") == (
            "s3cret-value"
        )

    def test_missing_env_variable_fails_fast(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("EAE_TEST_MISSING", raising=False)
        with pytest.raises(ConfigError) as excinfo:
            resolve_secret_reference("secret://env/EAE_TEST_MISSING")
        assert "EAE_TEST_MISSING" in str(excinfo.value)

    def test_empty_env_name_is_rejected(self) -> None:
        with pytest.raises(ConfigError):
            resolve_secret_reference("secret://env/")


class TestFileReferences:
    def test_file_reference_strips_trailing_newline(self, tmp_path) -> None:
        path = tmp_path / "secret.txt"
        path.write_text("file-secret\n", encoding="utf-8")
        assert resolve_secret_reference(f"secret://file/{path}") == "file-secret"

    def test_missing_file_is_a_config_error(self, tmp_path) -> None:
        missing = tmp_path / "nope.txt"
        with pytest.raises(ConfigError) as excinfo:
            resolve_secret_reference(f"secret://file/{missing}")
        assert "could not be read" in str(excinfo.value)


class TestReferenceParsing:
    def test_unsupported_kind_is_rejected(self) -> None:
        with pytest.raises(ConfigError):
            resolve_secret_reference("secret://vault/name")

    def test_reference_without_kind_is_rejected(self) -> None:
        with pytest.raises(ConfigError):
            resolve_secret_reference("secret://just-a-name")

    def test_plain_values_pass_through(self) -> None:
        assert resolve_secret_reference("plain text") == "plain text"
        assert resolve_secret_reference(42) == 42
        assert resolve_secret_reference(None) is None

    def test_legacy_placeholder_behaviour_is_unchanged(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("EAE_TEST_PLAIN", "from-env")
        assert _resolve_env("${EAE_TEST_PLAIN}") == "from-env"
        assert _resolve_env("${EAE_TEST_UNSET:-fallback}") == "fallback"
        assert _resolve_env("${EAE_TEST_UNSET}") == ""


class TestEncryptedReferences:
    def _crypto(self):
        pytest.importorskip("cryptography")
        from src.core.secret_refs import encrypt_secret, generate_key

        return encrypt_secret, generate_key

    def test_round_trip_with_an_env_key(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        encrypt_secret, generate_key = self._crypto()
        monkeypatch.setenv("EAE_CONFIG_KEY", generate_key())
        reference = encrypt_secret("minio-secret")
        assert reference.startswith(ENC_SCHEME)
        assert resolve_secret_reference(reference) == "minio-secret"

    def test_key_can_come_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        encrypt_secret, generate_key = self._crypto()
        key = generate_key()
        monkeypatch.setenv("EAE_CONFIG_KEY", key)
        reference = encrypt_secret("db-password")
        assert resolve_secret_reference(reference) == "db-password"

    def test_key_can_come_from_a_file(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path,
    ) -> None:
        encrypt_secret, generate_key = self._crypto()
        key = generate_key()
        key_file = tmp_path / "config.key"
        key_file.write_text(key + "\n", encoding="utf-8")
        monkeypatch.delenv("EAE_CONFIG_KEY", raising=False)
        monkeypatch.setenv("EAE_CONFIG_KEY_FILE", str(key_file))
        assert resolve_secret_reference(encrypt_secret("file-key-secret")) == (
            "file-key-secret"
        )

    def test_wrong_key_fails_without_echoing_the_token(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        encrypt_secret, generate_key = self._crypto()
        reference = encrypt_secret("top-secret", key=generate_key())
        monkeypatch.setenv("EAE_CONFIG_KEY", generate_key())
        token = reference[len(ENC_SCHEME):]
        with pytest.raises(ConfigError) as excinfo:
            resolve_secret_reference(reference)
        assert token not in str(excinfo.value)

    def test_missing_key_fails_fast(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        encrypt_secret, generate_key = self._crypto()
        reference = encrypt_secret("x", key=generate_key())
        monkeypatch.delenv("EAE_CONFIG_KEY", raising=False)
        monkeypatch.delenv("EAE_CONFIG_KEY_FILE", raising=False)
        with pytest.raises(ConfigError) as excinfo:
            resolve_secret_reference(reference)
        assert "EAE_CONFIG_KEY" in str(excinfo.value)

    def test_invalid_key_is_reported_as_config_error(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._crypto()
        monkeypatch.setenv("EAE_CONFIG_KEY", "not-a-fernet-key")
        with pytest.raises(ConfigError) as excinfo:
            resolve_secret_reference(f"{ENC_SCHEME}whatever")
        assert "valid Fernet key" in str(excinfo.value)


class TestConfigLoaderIntegration:
    def test_load_yaml_resolves_secret_references(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path,
    ) -> None:
        monkeypatch.setenv("EAE_TEST_LOAD_SECRET", "loaded")
        path = tmp_path / "settings.yaml"
        path.write_text(
            yaml.safe_dump(
                {
                    "object_storage": {
                        "secret_key": "secret://env/EAE_TEST_LOAD_SECRET",
                        "access_key": "${EAE_TEST_ACCESS:-default-access}",
                    }
                }
            ),
            encoding="utf-8",
        )
        loaded = _load_yaml(path)
        assert loaded["object_storage"]["secret_key"] == "loaded"
        assert loaded["object_storage"]["access_key"] == "default-access"

    def test_get_settings_resolves_references_in_raw(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path,
    ) -> None:
        monkeypatch.setenv("EAE_TEST_SETTINGS_SECRET", "settings-secret")
        (tmp_path / "settings.yaml").write_text(
            yaml.safe_dump(
                {"object_storage": {"secret_key": "secret://env/EAE_TEST_SETTINGS_SECRET"}}
            ),
            encoding="utf-8",
        )
        (tmp_path / "routing_rules.yaml").write_text("{}", encoding="utf-8")

        settings = get_settings(config_dir=tmp_path)
        assert settings.raw["object_storage"]["secret_key"] == "settings-secret"

    def test_a_missing_secret_reference_blocks_config_loading(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path,
    ) -> None:
        monkeypatch.delenv("EAE_TEST_ABSENT_SECRET", raising=False)
        (tmp_path / "settings.yaml").write_text(
            yaml.safe_dump(
                {"object_storage": {"secret_key": "secret://env/EAE_TEST_ABSENT_SECRET"}}
            ),
            encoding="utf-8",
        )
        (tmp_path / "routing_rules.yaml").write_text("{}", encoding="utf-8")

        with pytest.raises(ConfigError):
            get_settings(config_dir=tmp_path)
