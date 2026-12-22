"""Checks a JSON value against the shared schemas.

Responsibility: the small part of JSON Schema that ``schemas/`` uses for
events and approvals. A schema with any other keyword is refused when it is
loaded, so a change to the contract cannot be ignored without notice. A
property test holds the result equal to that of a full validator. It must not
say what was wrong, because that would quote the value.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import cast

type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None
type JsonObject = dict[str, JsonValue]

_NOTES = frozenset({"$schema", "$id", "$defs", "title", "description"})
_REF = "#/$defs/"


def _is_number(value: JsonValue) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


_TYPES: Mapping[str, Callable[[JsonValue], bool]] = {
    "null": lambda v: v is None,
    "boolean": lambda v: isinstance(v, bool),
    "string": lambda v: isinstance(v, str),
    "number": _is_number,
    "integer": lambda v: _is_number(v) and cast(float, v).is_integer(),
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
}


def _equal(one: JsonValue, two: JsonValue) -> bool:
    """JSON equality of two scalars: true is not 1."""
    return isinstance(one, bool) == isinstance(two, bool) and one == two


class Shapes:
    __slots__ = ("_definitions", "_variants")

    def __init__(self, schema: JsonObject) -> None:
        self._definitions = cast(dict[str, JsonObject], schema["$defs"])
        self._variants = cast(list[JsonObject], schema["oneOf"])
        for part in (*self._definitions.values(), *self._variants):
            _check_supported(part)

    def fits_variant(self, value: JsonValue) -> bool:
        """True when ``value`` fits one of the schema's own alternatives."""
        return any(self._fits(value, variant) for variant in self._variants)

    def fits_definition(self, value: JsonValue, name: str) -> bool:
        return self._fits(value, self._definitions[name])

    def _fits(self, value: JsonValue, schema: JsonObject) -> bool:
        return all(
            _KEYWORDS[keyword](self, value, argument, schema)
            for keyword, argument in schema.items()
            if keyword not in _NOTES
        )

    def _ref(self, value: JsonValue, argument: JsonValue, _: JsonObject) -> bool:
        return self.fits_definition(value, str(argument).removeprefix(_REF))

    def _one_of(self, value: JsonValue, argument: JsonValue, _: JsonObject) -> bool:
        return sum(self._fits(value, part) for part in cast(list[JsonObject], argument)) == 1

    def _type(self, value: JsonValue, argument: JsonValue, _: JsonObject) -> bool:
        names = argument if isinstance(argument, list) else [argument]
        return any(_TYPES[str(name)](value) for name in names)

    def _const(self, value: JsonValue, argument: JsonValue, _: JsonObject) -> bool:
        return _equal(value, argument)

    def _enum(self, value: JsonValue, argument: JsonValue, _: JsonObject) -> bool:
        return any(_equal(value, allowed) for allowed in cast(list[JsonValue], argument))

    def _required(self, value: JsonValue, argument: JsonValue, _: JsonObject) -> bool:
        return not isinstance(value, dict) or all(
            name in value for name in cast(list[str], argument)
        )

    def _properties(self, value: JsonValue, argument: JsonValue, _: JsonObject) -> bool:
        named = cast(dict[str, JsonObject], argument)
        return not isinstance(value, dict) or all(
            self._fits(item, named[name]) for name, item in value.items() if name in named
        )

    def _additional(self, value: JsonValue, argument: JsonValue, schema: JsonObject) -> bool:
        """``false``, or a schema for every property that is not a named one."""
        if not isinstance(value, dict):
            return True
        named = cast(JsonObject, schema.get("properties") or {})
        others = [item for name, item in value.items() if name not in named]
        if isinstance(argument, dict):
            return all(self._fits(item, argument) for item in others)
        return bool(argument) or not others

    def _items(self, value: JsonValue, argument: JsonValue, _: JsonObject) -> bool:
        part = cast(JsonObject, argument)
        return not isinstance(value, list) or all(self._fits(item, part) for item in value)

    def _min_items(self, value: JsonValue, argument: JsonValue, _: JsonObject) -> bool:
        return not isinstance(value, list) or len(value) >= cast(int, argument)

    def _max_items(self, value: JsonValue, argument: JsonValue, _: JsonObject) -> bool:
        return not isinstance(value, list) or len(value) <= cast(int, argument)

    def _unique_items(self, value: JsonValue, _: JsonValue, __: JsonObject) -> bool:
        """Used for lists of strings only."""
        return not isinstance(value, list) or len({repr(item) for item in value}) == len(value)


type _Check = Callable[[Shapes, JsonValue, JsonValue, JsonObject], bool]
_KEYWORDS: Mapping[str, _Check] = {
    "$ref": Shapes._ref,
    "oneOf": Shapes._one_of,
    "type": Shapes._type,
    "const": Shapes._const,
    "enum": Shapes._enum,
    "required": Shapes._required,
    "properties": Shapes._properties,
    "additionalProperties": Shapes._additional,
    "items": Shapes._items,
    "minItems": Shapes._min_items,
    "maxItems": Shapes._max_items,
    "uniqueItems": Shapes._unique_items,
}


def _check_supported(schema: JsonObject) -> None:
    """Raise for a keyword this module would otherwise skip."""
    unknown = schema.keys() - _KEYWORDS.keys() - _NOTES
    if unknown:
        raise ValueError(f"unsupported schema keywords: {sorted(unknown)}")
    named = schema.get("properties")
    parts = [*cast(JsonObject, named or {}).values(), schema.get("items")]
    parts += [schema.get("additionalProperties"), *cast(list[JsonValue], schema.get("oneOf") or [])]
    for part in parts:
        if isinstance(part, dict):
            _check_supported(part)
