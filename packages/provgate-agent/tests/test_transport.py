"""GatewayToolClient against a tiny in-memory MCP server that echoes what it received."""

from typing import Any

import mcp_types as types
from mcp import Client
from mcp.server import Server
from provgate import wire
from provgate.codecs.fides import FidesCodec
from provgate.errors import ErrorCode
from provgate.labelmap import LabelMap
from provgate.labels import (
    TOP,
    TRUSTED_TOOL_PUBLIC,
    UNTRUSTED_PUBLIC,
    USER_INPUT,
    Integrity,
    private_to,
)
from provgate_agent.outcomes import Completed, Denied, Failed, classify
from provgate_agent.ports import LabeledResult
from provgate_agent.transport import GatewayToolClient, argument_path

ECHO_LABELS = FidesCodec().encode(
    LabelMap.from_strings(
        {"$['structuredContent']['secret']": private_to(Integrity.UNTRUSTED, "alice")},
        TRUSTED_TOOL_PUBLIC,
    )
)


def echo_server() -> Server:
    async def list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
        schema = {"type": "object"}
        return types.ListToolsResult(
            tools=[
                types.Tool(name=n, input_schema=schema) for n in ("echo", "plain", "deny", "broken")
            ]
        )

    async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        received = dict(params.meta or {})
        echoed = {"arguments": params.arguments or {}, "meta": received, "secret": "s3"}
        content = [types.TextContent(type="text", text="ok")]
        if params.name == "plain":
            return types.CallToolResult(content=content)
        if params.name == "deny":
            meta = {
                wire.ERROR_CODE: ErrorCode.APPROVAL_REQUIRED.value,
                wire.APPROVAL_REQUEST: "ap-9",
            }
            return types.CallToolResult(content=content, is_error=True, _meta=meta)
        if params.name == "broken":
            return types.CallToolResult(content=content, _meta={wire.FIDES_LABELS: {"$": "bad"}})
        return types.CallToolResult(content=content, structured_content=echoed, _meta=ECHO_LABELS)

    return Server("echo", on_list_tools=list_tools, on_call_tool=call_tool)


async def test_labels_pc_and_approval_travel_in_meta_and_result_labels_decode():
    async with Client(echo_server()) as client:
        transport = GatewayToolClient(client)
        arg_labels = {"to": private_to(Integrity.TRUSTED_TOOL, "bob"), "body": USER_INPUT}
        pc = UNTRUSTED_PUBLIC
        result = await transport.call("echo", {"to": "bob", "body": "hi"}, arg_labels, pc, "ap-1")
    structured = result.data["structuredContent"]
    assert isinstance(structured, dict)
    meta = structured["meta"]
    assert isinstance(meta, dict)
    sent = FidesCodec().decode(meta)
    assert sent is not None
    assert sent.as_dict()[("arguments", "to")] == arg_labels["to"].join(arg_labels["to"])
    assert meta[wire.FIDES_LABELS][argument_path("body")] == {
        "integrity": "trusted",
        "confidentiality": ["public"],
    }
    assert argument_path("to") == "$['arguments']['to']"
    assert meta[wire.PC_LABEL] == {
        "integrity": "untrusted",
        "confidentiality": "public",
        "readers": None,
    }
    assert meta[wire.APPROVAL_ID] == "ap-1"
    assert structured["arguments"] == {"to": "bob", "body": "hi"}
    assert result.labels.label_at(("structuredContent", "secret")).readers.sorted() == ("alice",)
    assert result.labels.root == TRUSTED_TOOL_PUBLIC
    assert isinstance(classify(result), Completed)


async def test_unlabelled_result_is_untrusted_public_and_no_approval_key_without_id():
    async with Client(echo_server()) as client:
        transport = GatewayToolClient(client)
        plain = await transport.call("plain", {}, {}, USER_INPUT)
        echo = await transport.call("echo", {}, {}, private_to(Integrity.TRUSTED_USER, "a", "b"))
    assert plain.labels == LabelMap.whole(UNTRUSTED_PUBLIC)
    meta = echo.data["structuredContent"]["meta"]  # type: ignore[index, call-overload]
    assert wire.APPROVAL_ID not in meta
    assert meta[wire.PC_LABEL]["readers"] == ["a", "b"]


async def test_denials_map_to_typed_outcomes():
    async with Client(echo_server()) as client:
        transport = GatewayToolClient(client)
        denied = await transport.call("deny", {}, {}, USER_INPUT)
        broken = await transport.call("broken", {}, {}, USER_INPUT)
    assert denied.is_error
    assert denied.error_code == ErrorCode.APPROVAL_REQUIRED.value
    assert classify(denied) == Denied(ErrorCode.APPROVAL_REQUIRED, "ap-9")
    assert broken.labels == LabelMap.whole(TOP)


def test_classify_failures():
    whole = LabelMap.whole(UNTRUSTED_PUBLIC)
    assert classify(LabeledResult({}, whole, True, None)) == Failed(ErrorCode.TOOL_ERROR)
    assert classify(LabeledResult({}, whole, True, "weird")) == Failed(ErrorCode.TOOL_ERROR)
    assert classify(LabeledResult({}, whole, True, ErrorCode.UPSTREAM_TIMEOUT.value)) == Failed(
        ErrorCode.UPSTREAM_TIMEOUT
    )
    assert classify(
        LabeledResult({"_meta": {}}, whole, True, ErrorCode.DENIED_FLOW.value)
    ) == Denied(ErrorCode.DENIED_FLOW, None)
