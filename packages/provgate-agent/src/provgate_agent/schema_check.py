"""A typed wrapper around the jsonschema validator.

Responsibility: compile a JSON Schema once and answer "is this value valid"
and "where is the shallowest error" with typed results. The jsonschema package
ships no type information, so this module is the only place that imports it.
It must not format the invalid value into any message.
"""

from __future__ import annotations

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from provgate.canonical import JsonObject, JsonValue

type ErrorPath = tuple[str | int, ...]


class SchemaValidator:
    """A compiled Draft 2020-12 validator for one schema.

    The constructor trusts the schema (use it for schemas shipped in the
    package, which tests check); :meth:`checked` validates a schema from
    outside against the meta-schema beforehand.
    """

    def __init__(self, schema: JsonObject) -> None:
        self._validator = Draft202012Validator(schema)

    @staticmethod
    def checked(schema: JsonObject) -> SchemaValidator:
        """Raises SchemaError (from jsonschema) when ``schema`` is not a valid schema."""
        Draft202012Validator.check_schema(schema)
        return SchemaValidator(schema)

    def is_valid(self, value: JsonValue) -> bool:
        return bool(self._validator.is_valid(value))

    def error_path(self, value: JsonValue) -> ErrorPath | None:
        """Path of the deepest reported error, or None when valid."""
        best: ErrorPath | None = None
        for error in self._validator.iter_errors(value):
            path: ErrorPath = tuple(error.absolute_path)
            if best is None or len(path) > len(best):
                best = path
        return best

    def error_locations(self, value: JsonValue) -> tuple[tuple[str, ErrorPath], ...]:
        """Every top-level error as ``(keyword, path)``, sorted for determinism."""
        found = {
            (str(error.validator), tuple(error.absolute_path))
            for error in self._validator.iter_errors(value)
        }
        return tuple(sorted(found, key=lambda item: (item[0], [str(s) for s in item[1]])))


def schema_is_valid(schema: JsonObject) -> bool:
    """True when ``schema`` is itself a valid Draft 2020-12 schema."""
    try:
        Draft202012Validator.check_schema(schema)
    except Exception:
        return False
    return True
