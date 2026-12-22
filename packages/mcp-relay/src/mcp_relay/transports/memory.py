"""In-process upstream: an MCP SDK server object in the same process.

Responsibility: connect an SDK ``Client`` to a low-level ``mcp.server.Server``
or an SDK ``MCPServer`` in memory, for tests and for servers embedded in the
gateway. A FastMCP server is reached through its low-level server. It must not
spawn processes or open sockets.
"""

from __future__ import annotations

from contextlib import AsyncExitStack

from mcp import Client
from mcp.server import Server
from mcp.server.mcpserver import MCPServer

from mcp_relay.transports._client import DEFAULT_TIMEOUT_SECONDS, ClientUpstream
from mcp_relay.transports._connection import Connection
from mcp_relay.upstream import UpstreamIdentity


class InMemoryUpstream(ClientUpstream):
    """An upstream served by an SDK server object in this process."""

    def __init__[L](
        self,
        server_id: str,
        server: Server[L] | MCPServer,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        super().__init__(server_id, timeout_seconds)
        self._server = server

    def identity(self) -> UpstreamIdentity:
        return UpstreamIdentity(kind="memory")

    async def _open(self, stack: AsyncExitStack, connection: Connection) -> Client:
        return await stack.enter_async_context(self.client(self._server))
