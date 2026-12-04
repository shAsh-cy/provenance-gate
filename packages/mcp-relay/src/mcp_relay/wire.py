"""Conversion between MCP SDK models and the relay's JSON-shaped types.

Responsibility: turn ``mcp_types`` tool definitions and tool results into
``ToolDef`` and ``ToolResult`` and back, keeping the MCP wire shape (camelCase
keys, ``_meta``), and strip the SDK-managed ``io.modelcontextprotocol/*``
``_meta`` keys that belong to one hop and must not cross the relay. It must
not route, intercept or log tool data.
"""

from __future__ import annotations

from typing import Final, cast

import mcp_types
from pydantic import BaseModel

from mcp_relay.types import JsonObject, ToolDef, ToolResult

RESERVED_META_PREFIX: Final = "io.modelcontextprotocol/"
HOP_META_KEYS: Final = frozenset({"progressToken"})
"""Request ``_meta`` keys that only make sense on the hop they arrived on."""


def dump(model: BaseModel) -> JsonObject:
    """The model as wire JSON: camelCase keys, ``_meta``, no ``None`` fields."""
    return cast(JsonObject, model.model_dump(by_alias=True, mode="json", exclude_none=True))


def strip_hop_meta(meta: JsonObject) -> JsonObject:
    """``meta`` without SDK-managed reserved keys and hop-local keys."""
    return {
        key: value
        for key, value in meta.items()
        if not key.startswith(RESERVED_META_PREFIX) and key not in HOP_META_KEYS
    }


def tool_def(tool: mcp_types.Tool) -> ToolDef:
    """A relay ``ToolDef`` from an SDK tool. Title, icons and tool ``_meta`` are dropped."""
    wire = dump(tool)
    output = wire.get("outputSchema")
    annotations = wire.get("annotations")
    return ToolDef(
        name=tool.name,
        description=tool.description or "",
        input_schema=cast(JsonObject, wire.get("inputSchema", {"type": "object"})),
        output_schema=output if isinstance(output, dict) else None,
        annotations=annotations if isinstance(annotations, dict) else None,
    )


def sdk_tool(tool: ToolDef, exposed_name: str) -> mcp_types.Tool:
    """The SDK tool a downstream client sees under ``exposed_name``."""
    return mcp_types.Tool.model_validate({**tool.to_wire(), "name": exposed_name})


def tool_result(result: mcp_types.CallToolResult) -> ToolResult:
    """A relay ``ToolResult`` from an SDK result, without hop-local ``_meta`` keys."""
    converted = ToolResult.from_wire(dump(result))
    meta = strip_hop_meta(converted.meta)
    if meta == converted.meta:
        return converted
    return ToolResult(
        content=converted.content,
        structured_content=converted.structured_content,
        is_error=converted.is_error,
        meta=meta,
    )


def sdk_result(result: ToolResult) -> mcp_types.CallToolResult:
    """The SDK result the relay returns downstream; ``_meta`` is preserved."""
    return mcp_types.CallToolResult.model_validate(result.to_wire())
