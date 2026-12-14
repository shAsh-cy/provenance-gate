"""No-op MCP servers for the latency floor: a direct server, the relay with no
interceptors, and a bare SDK passthrough proxy.

Responsibility: one tool, ``noop``, that returns ``size`` bytes of text (2 when
``size`` is absent), served by the MCP SDK low-level Server; the relay
(``mcp_relay.RelayServer``) with an empty interceptor chain whose upstream is
that server in the same process, which is the floor the gateway is measured
against (ADR 0070: the same relay code, so the difference is exactly the
gateway's work); and the bare SDK passthrough proxy of ADR 0009, kept for
comparison with earlier numbers. Each is served over stdio or Streamable HTTP.
Run as ``python -m provgate_bench.perf.servers <direct|relay|proxy>
<stdio|http> [port]``. It must not add any interception, labelling or logging.
"""

from __future__ import annotations

import sys

import anyio
import mcp_types as types
from mcp import Client
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.server import RelayServer
from mcp_relay.transports import InMemoryUpstream
from starlette.applications import Starlette

TOOL = "noop"
SERVER_ID = "perf"


def payload(size: int) -> str:
    return "ok" if size <= 0 else "x" * size


def noop_server() -> Server:
    async def list_tools(ctx: object, params: object) -> types.ListToolsResult:
        schema = {"type": "object", "properties": {"size": {"type": "integer"}}}
        return types.ListToolsResult(tools=[types.Tool(name=TOOL, input_schema=schema)])

    async def call_tool(ctx: object, params: types.CallToolRequestParams) -> types.CallToolResult:
        size = (params.arguments or {}).get("size", 0)
        text = payload(size if isinstance(size, int) else 0)
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)])

    return Server("noop", on_list_tools=list_tools, on_call_tool=call_tool)


def proxy_server(upstream: Client) -> Server:
    async def list_tools(ctx: object, params: object) -> types.ListToolsResult:
        return await upstream.list_tools()

    async def call_tool(ctx: object, params: types.CallToolRequestParams) -> types.CallToolResult:
        return await upstream.call_tool(params.name, params.arguments or {})

    return Server("proxy", on_list_tools=list_tools, on_call_tool=call_tool)


def empty_relay() -> RelayServer:
    """The relay in front of the no-op server with no interceptors (the ADR 0070 floor)."""
    return RelayServer(UpstreamRegistry([InMemoryUpstream(SERVER_ID, noop_server())]), [])


async def serve(role: str, transport: str, port: int) -> None:  # pragma: no cover - subprocess
    if role == "direct":
        await _serve(noop_server(), transport, port)
        return
    if role == "relay":
        await _serve_relay(empty_relay(), transport, port)
        return
    async with Client(noop_server()) as upstream:
        await _serve(proxy_server(upstream), transport, port)


async def _serve_relay(relay: RelayServer, transport: str, port: int) -> None:  # pragma: no cover
    if transport == "stdio":
        await relay.serve_stdio()
        return
    await _uvicorn(relay.http_app(), port)


async def _serve(server: Server, transport: str, port: int) -> None:  # pragma: no cover
    if transport == "stdio":
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
        return
    await _uvicorn(server.streamable_http_app(stateless_http=True, json_response=True), port)


async def _uvicorn(app: Starlette, port: int) -> None:  # pragma: no cover - subprocess
    import uvicorn  # noqa: PLC0415 - only the HTTP floor needs it

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on")
    await uvicorn.Server(config).serve()


if __name__ == "__main__":  # pragma: no cover - subprocess entry point
    role_arg, transport_arg = sys.argv[1], sys.argv[2]
    port_arg = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    anyio.run(serve, role_arg, transport_arg, port_arg)
