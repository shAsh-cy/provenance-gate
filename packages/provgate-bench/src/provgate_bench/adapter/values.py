"""Conversion of AgentDojo Python values into JSON values.

Responsibility: turn tool return values and call arguments (Pydantic models,
datetimes, enums, nested lists and dicts) into the project's JSON value type
with one deterministic rule. It must not format text for a model; AgentDojo's
own formatter does that.
"""

from __future__ import annotations

from typing import cast

from mcp_relay.types import JsonObject, JsonValue
from pydantic import TypeAdapter

__all__ = ["JsonObject", "JsonValue", "to_json_object", "to_json_value"]

_ANY: TypeAdapter[object] = TypeAdapter(object)


def to_json_value(value: object) -> JsonValue:
    """JSON form of ``value`` as Pydantic serialises it in JSON mode."""
    return cast(JsonValue, _ANY.dump_python(value, mode="json"))


def to_json_object(value: dict[str, object]) -> JsonObject:
    """JSON form of a mapping with string keys."""
    return {str(k): to_json_value(v) for k, v in value.items()}
