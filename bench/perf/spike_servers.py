"""Servers for the Phase 0 passthrough spike: a no-op tool, and passthrough proxies.

Run as ``python spike_servers.py <impl> <role> <transport> [port]`` where impl is
``raw`` (MCP SDK low-level Server) or ``fastmcp``, role is ``direct`` or
``proxy`` (a passthrough proxy whose upstream is the no-op server in the same
process), and transport is ``stdio`` or ``http``.
"""

import sys

import anyio
import mcp_types as types
from mcp import Client
from mcp.server import Server
from mcp.server.stdio import stdio_server


def raw_upstream() -> Server:
    async def list_tools(ctx: object, params: object) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[types.Tool(name="noop", input_schema={"type": "object"})]
        )

    async def call_tool(ctx: object, params: object) -> types.CallToolResult:
        return types.CallToolResult(content=[types.TextContent(type="text", text="ok")])

    return Server("noop", on_list_tools=list_tools, on_call_tool=call_tool)


def fastmcp_upstream():
    from fastmcp import FastMCP

    srv = FastMCP("noop")

    @srv.tool
    def noop() -> str:
        """No-op."""
        return "ok"

    return srv


async def serve_raw(role: str, transport: str, port: int) -> None:
    upstream = raw_upstream()
    if role == "direct":
        await _serve_lowlevel(upstream, transport, port)
        return
    async with Client(upstream) as upc:

        async def list_tools(ctx: object, params: object) -> types.ListToolsResult:
            return await upc.list_tools()

        async def call_tool(
            ctx: object, params: types.CallToolRequestParams
        ) -> types.CallToolResult:
            return await upc.call_tool(params.name, params.arguments or {})

        await _serve_lowlevel(
            Server("proxy", on_list_tools=list_tools, on_call_tool=call_tool), transport, port
        )


async def _serve_lowlevel(server: Server, transport: str, port: int) -> None:
    if transport == "stdio":
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
        return
    import uvicorn

    app = server.streamable_http_app(stateless_http=True, json_response=True)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on")
    await uvicorn.Server(config).serve()


def serve_fastmcp(role: str, transport: str, port: int) -> None:
    from fastmcp.server import create_proxy

    srv = fastmcp_upstream()
    target = srv if role == "direct" else create_proxy(srv, name="proxy")
    if transport == "stdio":
        target.run(transport="stdio", show_banner=False)
    else:
        target.run(
            transport="http",
            host="127.0.0.1",
            port=port,
            show_banner=False,
            log_level="error",
            stateless_http=True,
            json_response=True,
        )


if __name__ == "__main__":
    impl, role, transport = sys.argv[1:4]
    port = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    if impl == "raw":
        anyio.run(serve_raw, role, transport, port)
    else:
        serve_fastmcp(role, transport, port)
