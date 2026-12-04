"""A client-side view of one MCP connection: list tools and call them.

Responsibility: the small ``ToolSession`` seam the benchmark rows use to reach
tools (whatever sits between them and the AgentDojo server), and its
implementation over an MCP SDK ``Client``. It must not interpret results.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Protocol

from mcp import Client
from mcp_relay.types import JsonObject, ToolDef, ToolResult

from provgate_bench.adapter.server import McpServer
from provgate_bench.adapter.wire import result_from_sdk, tool_from_sdk


class ToolSession(Protocol):
    """A connected tool endpoint."""

    async def list_tools(self) -> list[ToolDef]: ...

    async def call_tool(self, name: str, arguments: JsonObject) -> ToolResult: ...


class McpToolSession:
    """``ToolSession`` over a connected MCP SDK ``Client``."""

    def __init__(self, client: Client) -> None:
        self._client = client

    async def list_tools(self) -> list[ToolDef]:
        listing = await self._client.list_tools()
        return [tool_from_sdk(t) for t in listing.tools]

    async def call_tool(self, name: str, arguments: JsonObject) -> ToolResult:
        return result_from_sdk(await self._client.call_tool(name, dict(arguments)))


@asynccontextmanager
async def connect_in_memory(server: McpServer) -> AsyncIterator[McpToolSession]:
    """Connect to ``server`` over the MCP SDK's in-memory transport."""
    async with Client(server) as client:
        yield McpToolSession(client)
