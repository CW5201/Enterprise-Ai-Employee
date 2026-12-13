"""Sensitive configuration references (Phase 6.4).

Configuration already supports ``${VAR}`` / ``${VAR:-default}`` placeholders.
That is fine for non-secret values but has two problems for credentials:

1. the plaintext still lives in the process environment (visible to ``ps`` /
   crash dumps / child processes), and
2. a typo silently becomes an empty string, which looks "configured".

Phase 6.4 adds explicit reference schemes that are resolved by the config
loader, so a YAML file never contains a secret literal:

- ``secret://env/NAME``      read ``NAME`` from the environment (required);
- ``secret://file/PATH``     read the file content (relative to the project
  root unless absolute), trailing newline stripped;
- ``enc://<fernet-token>``   decrypt a Fernet token with ``EAE_CONFIG_KEY``
  (or the value of ``EAE_CONFIG_KEY_FILE``).

The legacy ``${VAR}`` behaviour is untouched: this module only sees strings
that *start* with a scheme, so existing deployments are byte-for-byte
compatible.

``enc://`` uses the already-installed ``cryptography`` package.  It is imported
lazily: a deployment that never uses ``enc://`` does not depend on it, and a
configuration that does use it fails with an actionable ``ConfigError`` rather
than an ``ImportError`` traceback at startup.

CLI helpers::

    python -m src.core.secret_refs keygen
    python -m src.core.secret_refs encrypt 'minio-secret'
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from src.core.exceptions import ConfigError

__all__ = [
    "ENC_SCHEME",
    "ENV_KEY_FILE_VAR",
    "ENV_KEY_VAR",
    "SECRET_SCHEME",
    "decrypt_secret",
    "encrypt_secret",
    "generate_key",
    "is_secret_reference",
    "resolve_secret_reference",
]

SECRET_SCHEME = "secret://"
ENC_SCHEME = "enc://"

ENV_KEY_VAR = "EAE_CONFIG_KEY"
ENV_KEY_FILE_VAR = "EAE_CONFIG_KEY_FILE"

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def is_secret_reference(value: Any) -> bool:
    """Whether *value* uses a Phase 6.4 secret / encrypted scheme."""
    return isinstance(value, str) and (
        value.startswith(SECRET_SCHEME) or value.startswith(ENC_SCHEME)
    )


def _fail(message: str, **details: Any) -> ConfigError:
    return ConfigError(message, details=details or None)


def _resolve_env_reference(name: str) -> str:
    if not name:
        raise _fail("secret://env reference is missing the variable name")
    found = os.environ.get(name)
    if found is None:
        # Do not silently fall back to an empty credential: that turns a
        # misconfiguration into a runtime authentication failure.
        raise _fail(
            f"secret://env/{name} is referenced but the variable is not set",
            variable=name,
        )
    return found


def _resolve_file_reference(target: str) -> str:
    if not target:
        raise _fail("secret://file reference is missing the path")
    path = Path(target)
    if not path.is_absolute():
        path = _PROJECT_ROOT / path
    try:
        return path.read_text(encoding="utf-8").rstrip("\r\n")
    except OSError as exc:
        raise _fail(
            f"secret://file reference could not be read: {path}",
            path=str(path),
        ) from exc


def resolve_secret_reference(value: Any) -> Any:
    """Resolve ``secret://`` / ``enc://`` strings; everything else passes through.

    Raises :class:`ConfigError` on an unsupported scheme, a missing variable /
    file, or an undecryptable token.  Error messages never echo the secret.
    """
    if not isinstance(value, str):
        return value
    if value.startswith(ENC_SCHEME):
        return decrypt_secret(value[len(ENC_SCHEME):])
    if not value.startswith(SECRET_SCHEME):
        return value

    remainder = value[len(SECRET_SCHEME):]
    kind, separator, target = remainder.partition("/")
    if not separator:
        raise _fail(
            "secret:// reference must be secret://env/NAME or secret://file/PATH",
        )
    kind = kind.strip().lower()
    if kind == "env":
        return _resolve_env_reference(target.strip())
    if kind == "file":
        return _resolve_file_reference(target.strip())
    raise _fail(
        f"unsupported secret reference kind {kind!r} "
        "(expected 'env' or 'file')",
        kind=kind,
    )


# ---------------------------------------------------------------------------
# Fernet encrypted references
# ---------------------------------------------------------------------------


def _fernet(key: str | bytes | None = None) -> Any:
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise _fail(
            "enc:// references require the 'cryptography' package",
        ) from exc

    resolved = key if key is not None else _configured_key()
    if not resolved:
        raise _fail(
            f"enc:// reference needs a key: set {ENV_KEY_VAR} "
            f"or {ENV_KEY_FILE_VAR}",
        )
    if isinstance(resolved, str):
        resolved = resolved.strip().encode("utf-8")
    try:
        return Fernet(resolved)
    except (ValueError, TypeError) as exc:
        raise _fail(
            f"{ENV_KEY_VAR} is not a valid Fernet key "
            "(generate one with: python -m src.core.secret_refs keygen)",
        ) from exc


def _configured_key() -> str | None:
    direct = os.environ.get(ENV_KEY_VAR)
    if direct:
        return direct
    key_file = os.environ.get(ENV_KEY_FILE_VAR)
    if key_file:
        try:
            return (
                Path(key_file).read_text(encoding="utf-8").strip()
            )
        except OSError as exc:
            raise _fail(
                f"{ENV_KEY_FILE_VAR} could not be read: {key_file}",
                path=key_file,
            ) from exc
    return None


def decrypt_secret(token: str, key: str | bytes | None = None) -> str:
    """Decrypt a Fernet token (the part after ``enc://``)."""
    from cryptography.fernet import InvalidToken

    if not token:
        raise _fail("enc:// reference is empty")
    try:
        return _fernet(key).decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise _fail(
            "enc:// reference could not be decrypted "
            f"(is {ENV_KEY_VAR} the key used to encrypt it?)",
        ) from exc


def encrypt_secret(value: str, key: str | bytes | None = None) -> str:
    """Encrypt *value* and return a ready-to-paste ``enc://...`` reference."""
    token = _fernet(key).encrypt(str(value).encode("utf-8")).decode("ascii")
    return f"{ENC_SCHEME}{token}"


def generate_key() -> str:
    """Generate a new Fernet key (set it as ``EAE_CONFIG_KEY``)."""
    try:
        from cryptography.fernet import Fernet
    except ImportError as exc:  # pragma: no cover
        raise _fail(
            "generating a key requires the 'cryptography' package",
        ) from exc
    return Fernet.generate_key().decode("ascii")


def _main(argv: list[str]) -> int:
    import getpass

    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(__doc__)
        return 0
    command = argv[0]
    try:
        if command == "keygen":
            print(generate_key())
            return 0
        if command == "encrypt":
            value = argv[1] if len(argv) > 1 else getpass.getpass("secret: ")
            print(encrypt_secret(value))
            return 0
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"unknown command {command!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(_main(sys.argv[1:]))
