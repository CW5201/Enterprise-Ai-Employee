"""JSON-Schema validation for skill contracts and run inputs (Phase 3.1).

Uses :mod:`jsonschema` (declared in ``requirements.txt``) so skill authors get
standard semantics instead of a hand-rolled subset.  Failures are normalised to
a stable ``{"path", "message", "validator"}`` list that the API can return to
the Skill Center UI.
"""

from __future__ import annotations

from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from src.skills.errors import SkillValidationError

__all__ = ["check_schema", "validate_inputs"]

_DRAFT = Draft202012Validator


def check_schema(schema: dict[str, Any] | None) -> None:
    """Validate that ``schema`` is a usable JSON Schema (or empty)."""
    if not schema:
        return
    try:
        _DRAFT.check_schema(schema)
    except SchemaError as exc:
        raise SkillValidationError(
            f"invalid skill input schema: {exc.message}",
            errors=[
                {
                    "path": _format_path(list(exc.absolute_path)),
                    "message": exc.message,
                    "validator": "schema",
                },
            ],
        ) from exc


def validate_inputs(
    schema: dict[str, Any] | None,
    inputs: dict[str, Any] | None,
) -> dict[str, Any]:
    """Validate run ``inputs`` against ``schema`` and return a clean dict.

    An empty schema still requires an object (skills are key/value contracts).
    Unknown top-level keys are rejected when the schema declares
    ``additionalProperties: false``; otherwise standard JSON Schema rules apply.
    """
    value = dict(inputs or {})
    if not schema:
        return value

    validator = _DRAFT(schema)
    errors = sorted(validator.iter_errors(value), key=lambda err: list(err.absolute_path))
    if not errors:
        return value

    normalised = [
        {
            "path": _format_path(list(err.absolute_path)),
            "message": err.message,
            "validator": str(err.validator or ""),
        }
        for err in errors
    ]
    first = normalised[0]
    where = first["path"] or "<root>"
    raise SkillValidationError(
        f"invalid skill input at {where}: {first['message']}",
        errors=normalised,
    )


def _format_path(parts: list[Any]) -> str:
    text = ""
    for part in parts:
        if isinstance(part, int):
            text += f"[{part}]"
        elif text:
            text += f".{part}"
        else:
            text = str(part)
    return text
