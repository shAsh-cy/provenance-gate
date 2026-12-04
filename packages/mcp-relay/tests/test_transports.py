"""Transports without subprocesses or sockets: in-memory client, identities, launch plans."""

import json
import sys

import anyio
import mcp_types
import pytest
from mcp.server import Server
from mcp.server.mcpserver import MCPServer
from mcp_relay.errors import SandboxRefusedError, UpstreamError, UpstreamTimeout
from mcp_relay.sandbox.spec import SandboxSpec
from mcp_relay.transports import HttpUpstream, InMemoryUpstream, StdioUpstream
from mcp_relay.transports.stdio import SandboxReport, file_sha256


def paged_server(delay=0.0) -> Server:
    async def list_tools(ctx, params):
        cursor = params.cursor if params else None
        if cursor is None:
            return mcp_types.ListToolsResult(
                tools=[mcp_types.Tool(name="a", input_schema={"type": "object"})], next_cursor="2"
            )
        return mcp_types.ListToolsResult(
            tools=[mcp_types.Tool(name="b", input_schema={"type": "object"})]
        )

    async def call_tool(ctx, params):
        if params.name == "fail":
            raise RuntimeError("upstream internal detail")
        await anyio.sleep(delay)
        return mcp_types.CallToolResult(
            content=[mcp_types.TextContent(type="text", text="done")],
            meta={"io.modelcontextprotocol/serverInfo": {"name": "x"}, "label": "kept"},
        )

    return Server("paged", on_list_tools=list_tools, on_call_tool=call_tool)


async def test_in_memory_lists_every_page_and_calls():
    async with InMemoryUpstream("p", paged_server()) as up:
        assert [t.name for t in await up.list_tools()] == ["a", "b"]
        result = await up.call_tool("a", {}, {"trace": "t", "progressToken": 1})
        assert result.content == [{"type": "text", "text": "done"}]
        assert result.meta == {"label": "kept"}
        assert up.identity().kind == "memory"
        await up.connect()


async def test_in_memory_errors_are_typed_without_upstream_text():
    async with InMemoryUpstream("p", paged_server()) as up:
        with pytest.raises(UpstreamError) as caught:
            await up.call_tool("fail", {}, {})
    assert "upstream internal detail" not in str(caught.value)
    assert caught.value.server_id == "p"


async def test_in_memory_timeout_is_typed():
    async with InMemoryUpstream("p", paged_server(delay=5), timeout_seconds=0.2) as up:
        with pytest.raises(UpstreamTimeout):
            await up.call_tool("a", {}, {})


async def test_list_errors_are_typed():
    async def broken_list(ctx, params):
        raise RuntimeError("nope")

    async with InMemoryUpstream("p", Server("b", on_list_tools=broken_list)) as up:
        with pytest.raises(UpstreamError):
            await up.list_tools()


async def test_lazy_connect_and_close_are_idempotent():
    up = InMemoryUpstream("p", paged_server())
    assert [t.name for t in await up.list_tools()] == ["a", "b"]
    await up.aclose()
    await up.aclose()


async def test_mcpserver_instance_is_accepted():
    server = MCPServer("m")

    @server.tool()
    def hello(name: str) -> str:
        return f"hi {name}"

    async with InMemoryUpstream("m", server) as up:
        result = await up.call_tool("hello", {"name": "x"}, {})
    assert result.content[0]["text"] == "hi x"


def test_stdio_identity_hashes_the_executable_and_records_env_names_only():
    up = StdioUpstream("s", "python3", ["-m", "x"], env=(("TOKEN", "secret"), ("A", "1")))
    ident = up.identity()
    assert ident.kind == "stdio"
    assert ident.executable is not None
    assert ident.executable_sha256 == file_sha256(ident.executable)
    assert ident.argv == ("python3", "-m", "x")
    assert ident.env_names == ("A", "TOKEN")
    assert "secret" not in json.dumps(ident.to_json())


def test_stdio_unsandboxed_launch_uses_exactly_env():
    up = StdioUpstream("s", sys.executable, ["-V"], cwd="/tmp", env=(("A", "1"),))
    launch = up.launch()
    assert launch.argv == (sys.executable, "-V")
    assert launch.env == {"A": "1"}
    assert launch.payload is None
    assert up.sandbox_report is None


def test_stdio_sandboxed_launch_keeps_the_spec_out_of_argv_and_env():
    spec = SandboxSpec(env=(("API_KEY", "value-123"),))
    up = StdioUpstream("s", sys.executable, ["-m", "srv"], sandbox=spec)
    launch = up.launch()
    assert "value-123" not in " ".join(launch.argv)
    assert launch.env == {}
    assert launch.argv[launch.payload_fd_slot - 1] == "--spec-fd"
    assert launch.argv[-3:] == (sys.executable, "-m", "srv")
    assert SandboxSpec.from_json(launch.payload.decode()) == spec
    assert up.identity().env_names == ("API_KEY",)


def test_stdio_rejects_env_with_a_sandbox():
    with pytest.raises(ValueError, match=r"sandbox\.env"):
        StdioUpstream("s", "x", sandbox=SandboxSpec(), env=(("A", "1"),))


def test_stdio_missing_executable():
    up = StdioUpstream("s", "definitely-not-a-command-xyz")
    with pytest.raises(UpstreamError):
        up.identity()


def test_sandbox_report_parse():
    line = '{"provgate_sandbox":{"applied":["rlimits"],"missing":["x"],"landlock_abi":2}}'
    assert SandboxReport.parse(line) == SandboxReport(("rlimits",), ("x",), 2)
    assert SandboxReport.parse("Traceback") is None
    assert SandboxReport.parse('{"other": 1}') is None


async def test_stderr_report_and_refusal_mapping():
    up = StdioUpstream("s", sys.executable, sandbox=SandboxSpec(mode="required"))
    up._report_seen = anyio.Event()
    up._on_stderr("server noise")
    assert up.sandbox_report is None
    up._on_stderr(
        '{"provgate_sandbox":{"applied":[],"missing":["landlock_filesystem"],"landlock_abi":0}}'
    )
    assert up.sandbox_report.missing == ("landlock_filesystem",)
    refused = await up._refusal_or(RuntimeError("closed"))
    assert isinstance(refused, SandboxRefusedError)
    assert refused.missing == ("landlock_filesystem",)


async def test_no_refusal_without_sandbox_or_in_best_effort():
    plain = StdioUpstream("s", sys.executable)
    err = RuntimeError("x")
    assert await plain._refusal_or(err) is err
    best = StdioUpstream("s", sys.executable, sandbox=SandboxSpec(mode="best_effort"))
    best._on_stderr('{"provgate_sandbox":{"applied":[],"missing":["a"],"landlock_abi":0}}')
    assert await best._refusal_or(err) is err


def test_http_identity_has_no_fingerprint_for_http():
    up = HttpUpstream("h", "http://127.0.0.1:1/mcp", {"Authorization": "Bearer secret"})
    ident = up.identity()
    assert ident.kind == "http"
    assert ident.url == "http://127.0.0.1:1/mcp"
    assert ident.tls_fingerprint_sha256 is None
    assert "secret" not in json.dumps(ident.to_json())
