"""No-op MCP servers for the latency floor: a direct server and a bare SDK passthrough proxy.

Responsibility: one tool, ``noop``, that returns ``size`` bytes of text (2 when
``size`` is absent), served by the MCP SDK low-level Server; and a passthrough
proxy whose upstream is that server in the same process, served over stdio or
Streamable HTTP. Run as ``python -m provgate_bench.perf.servers <direct|proxy>
<stdio|http> [port]``. This is the floor the gateway is measured against
(ADR 0009). It must not add any interception, labelling or logging.
"""

from __future__ import annotations

import sys

import anyio
import mcp_types as types
from mcp import Client
from mcp.server import Server
from mcp.server.stdio import stdio_server

TOOL = "noop"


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


async def serve(role: str, transport: str, port: int) -> None:  # pragma: no cover - subprocess
    if role == "direct":
        await _serve(noop_server(), transport, port)
        return
    async with Client(noop_server()) as upstream:
        await _serve(proxy_server(upstream), transport, port)


async def _serve(server: Server, transport: str, port: int) -> None:  # pragma: no cover
    if transport == "stdio":
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
        return
    import uvicorn  # noqa: PLC0415 - only the HTTP floor needs it

    app = server.streamable_http_app(stateless_http=True, json_response=True)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on")
    await uvicorn.Server(config).serve()


if __name__ == "__main__":  # pragma: no cover - subprocess entry point
    role_arg, transport_arg = sys.argv[1], sys.argv[2]
    port_arg = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    anyio.run(serve, role_arg, transport_arg, port_arg)
