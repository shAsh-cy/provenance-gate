"""The JSON Schema a planner's answer is constrained to.

Responsibility: derive from the shipped plan schema (``plan.schema.json``) and
the approved tool catalog the schema sent with every planner request, in which
a call's ``tool`` is an enum of the approved tool names. Whatever it accepts,
the plan schema accepts too. A provider that enforces it saves re-plans; that
is a convenience, not a security control. The runtime validates every answer
in full (:class:`~provgate_agent.dsl.schema.PlanLoader`, then the static
checker, then the gateway) and never assumes that the provider enforced
anything (ADR 0075). This module must not read tool results, and must not be
used to accept a plan.
"""

from __future__ import annotations

from provgate.canonical import JsonObject, JsonValue

from provgate_agent.catalog import ToolCatalog, ToolEntry
from provgate_agent.dsl.schema import plan_schema
from provgate_agent.sanitize import sanitize_name

_DROPPED = ("$schema", "$id", "title", "description")


def offered_tools(catalog: ToolCatalog) -> tuple[ToolEntry, ...]:
    """The approved tools a planner is told about, in the prompt and in the schema.

    A tool whose name the sanitiser would change (invisible or control characters, runs of
    spaces, over the length limit) is left out of both: shown as it is, the name could carry
    hidden text; shown sanitised, it would name a tool that does not exist.
    """
    return tuple(e for e in catalog.entries() if sanitize_name(e.name) == e.name)


def plan_output_schema(catalog: ToolCatalog) -> JsonObject:
    """The plan schema with ``tool`` limited to the approved names.

    Without an approved tool there is no call to write, so the call node is left out.
    """
    schema = {k: v for k, v in plan_schema().items() if k not in _DROPPED}
    definitions = _object(schema["$defs"])
    nodes = _object(definitions["node"])["oneOf"]
    assert isinstance(nodes, list)
    names: list[JsonValue] = [entry.name for entry in offered_tools(catalog)]
    limited: list[JsonValue] = [
        _limit_tool(_object(n), names) for n in nodes if names or not _is_call(_object(n))
    ]
    definitions["node"] = {"oneOf": limited}
    return schema


def _is_call(node: JsonObject) -> bool:
    return "tool" in _object(node["properties"])


def _limit_tool(node: JsonObject, names: list[JsonValue]) -> JsonObject:
    if not _is_call(node):
        return node
    properties = _object(node["properties"])
    return {**node, "properties": {**properties, "tool": {"type": "string", "enum": names}}}


def _object(value: JsonValue) -> JsonObject:
    assert isinstance(value, dict)
    return value
