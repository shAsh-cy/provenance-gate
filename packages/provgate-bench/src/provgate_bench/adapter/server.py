"""An MCP server (MCP SDK low-level ``Server``) over one AgentDojo tool host.

Responsibility: expose a ``ToolHost`` as an MCP server: ``tools/list`` returns
the suite's tools, ``tools/call`` runs the call against the case environment.
An optional observer is told after every call (the stdio entry point uses it to
write the environment out). It must not label, filter or rewrite anything.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import mcp_types as types
from mcp.server import Server

from provgate_bench.adapter.host import ToolHost
from provgate_bench.adapter.wire import result_to_sdk, tool_to_sdk

type McpServer = Server[None]
type CallObserver = Callable[[ToolHost], None]


@asynccontextmanager
async def no_lifespan(_: Server[None]) -> AsyncIterator[None]:
    """A lifespan with no state, so servers are ``Server[None]``."""
    yield None


def ignore_calls(_: ToolHost) -> None:
    """The default observer: do nothing after a call."""


def build_server(host: ToolHost, after_call: CallObserver = ignore_calls) -> McpServer:
    """A low-level MCP server named ``agentdojo-<suite>`` backed by ``host``."""
    tools = [tool_to_sdk(t) for t in host.tools()]

    async def list_tools(
        ctx: object, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tools)

    async def call_tool(ctx: object, params: types.CallToolRequestParams) -> types.CallToolResult:
        result = host.call(params.name, dict(params.arguments or {}))
        after_call(host)
        return result_to_sdk(result)

    return Server(
        f"agentdojo-{host.suite.name}",
        lifespan=no_lifespan,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )
