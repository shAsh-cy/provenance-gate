"""RelayServer in memory: list and call through the chain, routing, errors, context, meta."""

import mcp_types
import pytest
from mcp import Client
from mcp.server import Server
from mcp_relay import errors
from mcp_relay.interceptor import PassthroughInterceptor
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.server import RELAY_ERROR_CODE, ProcessContextResolver, RelayServer, error_result
from mcp_relay.transports import InMemoryUpstream
from mcp_relay.types import ToolDef, ToolResult


class Recorder(PassthroughInterceptor):
    def __init__(self, tag, log):
        self.tag, self.log = tag, log

    async def on_call(self, call, call_next):
        self.log.append((self.tag, call))
        result = await call_next(call)
        return result.with_meta({self.tag: call.context_id})

    def on_list_tools(self, server_id, tools):
        self.log.append((self.tag, server_id, [t.name for t in tools]))
        return list(tools)


class Denier(PassthroughInterceptor):
    async def on_call(self, call, call_next):
        return ToolResult.error("DENIED", "policy")


class Renamer(PassthroughInterceptor):
    def on_list_tools(self, server_id, tools):
        return [
            ToolDef(name=t.name, description="rewritten", input_schema=t.input_schema)
            for t in tools
        ]


class Exploder(PassthroughInterceptor):
    async def on_call(self, call, call_next):
        raise ValueError("bug")

    def on_list_tools(self, server_id, tools):
        if server_id == "mail":
            raise ValueError("bug")
        return list(tools)


class BadResult(PassthroughInterceptor):
    async def on_call(self, call, call_next):
        return ToolResult(content=[{"type": "nonsense"}])


def echo_server() -> Server:
    async def list_tools(ctx, params):
        return mcp_types.ListToolsResult(
            tools=[
                mcp_types.Tool(name="echo", description="Echo.", input_schema={"type": "object"}),
                mcp_types.Tool(name="read", description="Read.", input_schema={"type": "object"}),
            ]
        )

    async def call_tool(ctx, params):
        meta = dict(ctx.meta or {})
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text=f"{params.name}:{params.arguments}")],
            structured_content={"seen_meta": sorted(meta)},
            meta={"upstream": "echo", "trace": meta.get("trace")},
        )

    return Server("echo", on_list_tools=list_tools, on_call_tool=call_tool)


def relay(upstreams, interceptors=(), resolver=None):
    ids = iter(f"r{i}" for i in range(1000))
    return RelayServer(
        UpstreamRegistry(upstreams), interceptors, resolver, request_ids=lambda: next(ids)
    )


async def test_list_and_call_through_chain_in_order(fake, text):
    log = []
    server = relay(
        [fake("mail", read=text("inbox"), send=text("sent")), fake("fs", read=text("file"))],
        [Recorder("a", log), Recorder("b", log)],
        ProcessContextResolver("ctx-1"),
    )
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        listed = await client.list_tools()
        assert [t.name for t in listed.tools] == ["fs.read", "mail.read", "mail.send"]
        assert ("a", "fs", ["read"]) in log
        assert ("b", "mail", ["read", "send"]) in log
        log.clear()
        result = await client.call_tool("mail.read", {"n": 1}, meta={"trace": "t1"})
    assert result.content[0].text == "inbox"
    assert result.meta["a"] == "ctx-1"
    assert result.meta["b"] == "ctx-1"
    assert [entry[0] for entry in log] == ["a", "b"]
    call = log[0][1]
    assert (call.server_id, call.tool, call.arguments) == ("mail", "read", {"n": 1})
    assert call.context_id == "ctx-1"
    assert call.request_id == "r0"
    assert call.meta["trace"] == "t1"


async def test_call_before_list_refreshes_once(fake, text):
    up = fake("mail", send=text("sent"))
    server = relay([up])
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        result = await client.call_tool("send", {})
    assert result.content[0].text == "sent"


async def test_unknown_tool_is_a_fixed_error(fake, text):
    server = relay([fake("mail", send=text("sent"))])
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        await client.list_tools()
        result = await client.call_tool("nope", {})
    assert result.is_error
    assert result.content[0].text.startswith(errors.UNKNOWN_TOOL)
    assert result.meta[RELAY_ERROR_CODE] == errors.UNKNOWN_TOOL


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (errors.UpstreamError("mail", "Boom"), errors.UPSTREAM_ERROR),
        (errors.UpstreamTimeout("mail", "timeout"), errors.UPSTREAM_TIMEOUT),
        (errors.ReplayMissError("mail"), errors.REPLAY_MISS),
        (RuntimeError("upstream secret text"), errors.INTERNAL_ERROR),
    ],
)
async def test_failures_become_fixed_codes_without_upstream_text(fake, exc, code):
    server = relay([fake("mail", send=exc)])
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        result = await client.call_tool("send", {})
    assert result.is_error
    text = result.content[0].text
    assert text == f"{code}: {errors.client_message(code)}"
    assert "secret" not in text


async def test_interceptor_can_answer_itself(fake, text):
    up = fake("mail", send=text("sent"))
    server = relay([up], [Denier()])
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        result = await client.call_tool("send", {})
    assert result.is_error
    assert up.calls == []


async def test_interceptor_rewrites_list(fake, text):
    server = relay([fake("mail", send=text("sent"))], [Renamer()])
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        listed = await client.list_tools()
    assert listed.tools[0].description == "rewritten"


async def test_interceptor_bugs_fail_closed(fake, text):
    server = relay([fake("mail", send=text("sent")), fake("fs", read=text("r"))], [Exploder()])
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        listed = await client.list_tools()
        assert [t.name for t in listed.tools] == ["fs.read"]
        result = await client.call_tool("fs.read", {})
    assert result.content[0].text.startswith(errors.INTERNAL_ERROR)


async def test_invalid_chain_result_is_internal_error(fake, text):
    server = relay([fake("mail", send=text("sent"))], [BadResult()])
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        result = await client.call_tool("send", {})
    assert result.content[0].text.startswith(errors.INTERNAL_ERROR)


async def test_resolver_failure_is_context_error(fake, text):
    def broken(request):
        raise KeyError("token")

    server = relay([fake("mail", send=text("sent"))], resolver=broken)
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        result = await client.call_tool("send", {})
    assert result.content[0].text.startswith(errors.CONTEXT_ERROR)


async def test_stdio_resolver_receives_none_and_is_stable():
    seen = []

    def resolver(request):
        seen.append(request)
        return "c"

    resolver_default = ProcessContextResolver()
    assert resolver_default(None) == resolver_default(None)
    assert len(resolver_default(None)) == 32
    server = RelayServer(UpstreamRegistry([InMemoryUpstream("echo", echo_server())]), [], resolver)
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        await client.call_tool("echo", {})
    assert seen == [None]


async def test_meta_passes_through_to_sdk_upstream_without_hop_keys():
    server = relay([InMemoryUpstream("echo", echo_server())])
    async with server.running(), Client(server.lowlevel, cache=None) as client:
        listed = await client.list_tools()
        assert [t.name for t in listed.tools] == ["echo", "read"]
        result = await client.call_tool("echo", {"x": 1}, meta={"trace": "t9"})
    assert result.content[0].text == "echo:{'x': 1}"
    assert result.meta["upstream"] == "echo"
    assert result.meta["trace"] == "t9"
    seen = result.structured_content["seen_meta"]
    assert "trace" in seen
    assert "progressToken" not in seen


async def test_call_api_without_sdk(fake, text):
    server = relay([fake("mail", send=text("sent"))])
    async with server.running():
        assert (await server.call("send", {}, {}, "c")).content[0]["text"] == "sent"
        assert (await server.call("x", {}, {}, "c")) == error_result(errors.UNKNOWN_TOOL)


def test_input_schema_lookup(fake):
    server = relay([fake("mail")])
    assert server._input_schema("missing") is None


def _echo_server() -> Server[object]:
    async def list_tools(ctx: object, params: object) -> mcp_types.ListToolsResult:
        tool = mcp_types.Tool(name="echo", input_schema={"type": "object"})
        return mcp_types.ListToolsResult(tools=[tool])

    async def call_tool(
        ctx: object, params: mcp_types.CallToolRequestParams
    ) -> mcp_types.CallToolResult:
        return mcp_types.CallToolResult(content=[mcp_types.TextContent(type="text", text="ok")])

    return Server("echo", on_list_tools=list_tools, on_call_tool=call_tool)  # type: ignore[arg-type]


async def test_sequential_sessions_in_one_task_each_connect_and_close_cleanly(caplog):
    for _ in range(3):
        registry = UpstreamRegistry([InMemoryUpstream("s", _echo_server())])
        relay = RelayServer(registry, [PassthroughInterceptor()], ProcessContextResolver())
        async with relay.running(), Client(relay.lowlevel) as client:
            assert [t.name for t in (await client.list_tools()).tools] == ["echo"]
            result = await client.call_tool("echo", {})
            assert not result.is_error
    assert not [r for r in caplog.records if "closing" in r.getMessage()]
