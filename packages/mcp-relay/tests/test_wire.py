"""Conversion between SDK models and relay types keeps the MCP wire shape."""

import mcp_types
from mcp_relay import errors, wire
from mcp_relay.types import ToolDef, ToolResult


def test_tool_round_trip_keeps_schemas_and_annotations():
    sdk = mcp_types.Tool.model_validate(
        {
            "name": "read",
            "description": "Read.",
            "title": "Read",
            "inputSchema": {"type": "object", "properties": {"p": {"type": "string"}}},
            "outputSchema": {"type": "object"},
            "annotations": {"readOnlyHint": True},
            "_meta": {"x": 1},
        }
    )
    tool = wire.tool_def(sdk)
    assert tool == ToolDef(
        name="read",
        description="Read.",
        input_schema={"type": "object", "properties": {"p": {"type": "string"}}},
        output_schema={"type": "object"},
        annotations={"readOnlyHint": True},
    )
    back = wire.sdk_tool(tool, "fs.read")
    assert back.name == "fs.read"
    assert wire.dump(back)["inputSchema"] == tool.input_schema
    assert back.annotations is not None
    assert back.annotations.read_only_hint is True


def test_tool_without_description_or_extras():
    tool = wire.tool_def(mcp_types.Tool(name="n", input_schema={"type": "object"}))
    assert tool.description == ""
    assert tool.output_schema is None
    assert tool.annotations is None


def test_result_conversion_keeps_meta_structured_and_error_flag():
    sdk = mcp_types.CallToolResult.model_validate(
        {
            "content": [{"type": "text", "text": "hi"}],
            "structuredContent": {"k": 1},
            "isError": True,
            "_meta": {
                "ifc": {"integrity": "trusted"},
                "io.modelcontextprotocol/serverInfo": {"name": "up"},
            },
        }
    )
    result = wire.tool_result(sdk)
    assert result == ToolResult(
        content=[{"type": "text", "text": "hi"}],
        structured_content={"k": 1},
        is_error=True,
        meta={"ifc": {"integrity": "trusted"}},
    )
    back = wire.dump(wire.sdk_result(result))
    assert back["_meta"] == {"ifc": {"integrity": "trusted"}}
    assert back["structuredContent"] == {"k": 1}
    assert back["isError"] is True


def test_result_without_reserved_meta_is_returned_unchanged():
    sdk = mcp_types.CallToolResult(content=[], meta={"a": 1})
    assert wire.tool_result(sdk).meta == {"a": 1}


def test_strip_hop_meta():
    meta = {"progressToken": 3, "io.modelcontextprotocol/clientInfo": {}, "trace": "t"}
    assert wire.strip_hop_meta(meta) == {"trace": "t"}


def test_error_messages_are_fixed():
    assert (
        errors.client_message(errors.UNKNOWN_TOOL) == errors.CLIENT_MESSAGES["RELAY_UNKNOWN_TOOL"]
    )
    assert errors.client_message("nonsense") == errors.CLIENT_MESSAGES[errors.INTERNAL_ERROR]
    exc = errors.SandboxRefusedError("s", ("landlock_filesystem",))
    assert exc.code == errors.SANDBOX_REFUSED
    assert exc.missing == ("landlock_filesystem",)
    assert "landlock_filesystem" in str(exc)
    assert errors.UpstreamTimeout("s").code == errors.UPSTREAM_TIMEOUT
    assert isinstance(errors.ReplayMissError("s"), errors.UpstreamError)
