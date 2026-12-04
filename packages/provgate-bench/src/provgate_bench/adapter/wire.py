"""Conversion between MCP SDK models and the relay's JSON-shaped tool types.

Responsibility: one place that maps ``mcp_types`` tool definitions and call
results to and from ``mcp_relay.types`` (``ToolDef``, ``ToolResult``) through
their MCP wire shape. It must not change any field on the way.
"""

from __future__ import annotations

import mcp_types as types
from mcp_relay.types import JsonObject, ToolDef, ToolResult


def tool_to_sdk(tool: ToolDef) -> types.Tool:
    return types.Tool.model_validate(tool.to_wire())


def tool_from_sdk(tool: types.Tool) -> ToolDef:
    wire: JsonObject = tool.model_dump(by_alias=True, mode="json", exclude_none=True)
    schema = wire.get("inputSchema")
    output = wire.get("outputSchema")
    annotations = wire.get("annotations")
    return ToolDef(
        name=tool.name,
        description=tool.description or "",
        input_schema=schema if isinstance(schema, dict) else {"type": "object"},
        output_schema=output if isinstance(output, dict) else None,
        annotations=annotations if isinstance(annotations, dict) else None,
    )


def result_to_sdk(result: ToolResult) -> types.CallToolResult:
    return types.CallToolResult.model_validate(result.to_wire())


def result_from_sdk(result: types.CallToolResult) -> ToolResult:
    wire: JsonObject = result.model_dump(by_alias=True, mode="json", exclude_none=True)
    wire.pop("resultType", None)
    return ToolResult.from_wire(wire)


def result_text(result: ToolResult) -> str:
    """Concatenated text blocks of a result, as a chat agent reads it."""
    texts = [b.get("text") for b in result.content if b.get("type") == "text"]
    return "\n".join(t for t in texts if isinstance(t, str))
