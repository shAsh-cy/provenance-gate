"""Shared machinery for upstreams reached through the MCP SDK ``Client``.

Responsibility: own one connected ``mcp.Client`` per upstream, list tools page
by page within a bound, call tools with a timeout, pass the request ``_meta``
through, convert results to ``ToolResult``, and map every failure to a typed
relay exception that carries the exception class name, never upstream text.
``connect`` and ``aclose`` must run in the same task (the SDK client holds
task groups). It must not know how a transport reaches its server.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from contextlib import AsyncExitStack
from typing import Final, cast

import anyio
import mcp_types
from mcp import Client, StdioServerParameters
from mcp.client import Transport
from mcp.server import Server
from mcp.server.mcpserver import MCPServer

from mcp_relay import wire
from mcp_relay.errors import UpstreamError, UpstreamTimeout
from mcp_relay.types import JsonObject, ToolDef, ToolResult
from mcp_relay.upstream import UpstreamIdentity

logger = logging.getLogger(__name__)

MAX_TOOL_PAGES: Final = 64
"""tools/list pages read from one upstream before the listing is cut off."""

DEFAULT_TIMEOUT_SECONDS: Final = 60.0


class ClientUpstream(ABC):
    """An upstream behind an SDK ``Client``. Subclasses say how to build the client."""

    def __init__(self, server_id: str, timeout_seconds: float) -> None:
        self.server_id = server_id
        self._timeout = timeout_seconds
        self._stack: AsyncExitStack | None = None
        self._client: Client | None = None

    @abstractmethod
    def identity(self) -> UpstreamIdentity: ...

    @abstractmethod
    async def _open(self, stack: AsyncExitStack) -> Client:
        """Build and enter the client on ``stack``; return it connected.

        No cancel scope may wrap this call: the client enters task groups that
        outlive it. The handshake is bounded by ``client_options``' read timeout.
        """

    async def connect(self) -> None:
        """Connect to the server. Idempotent."""
        if self._client is not None:
            return
        stack = AsyncExitStack()
        try:
            self._client = await self._open(stack)
        except Exception as exc:
            await _close_shielded(stack)
            raise self._map_error(exc) from exc
        except BaseException:
            await _close_shielded(stack)
            raise
        self._stack = stack

    async def aclose(self) -> None:
        """Disconnect. Must run in the task that called ``connect``."""
        stack, self._stack, self._client = self._stack, None, None
        if stack is not None:
            await stack.aclose()

    async def __aenter__(self) -> ClientUpstream:
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def list_tools(self) -> list[ToolDef]:
        client = await self._connected()
        tools: list[ToolDef] = []
        cursor: str | None = None
        try:
            for _ in range(MAX_TOOL_PAGES):
                with anyio.fail_after(self._timeout):
                    page = await client.list_tools(cursor=cursor, cache_mode="refresh")
                tools.extend(wire.tool_def(tool) for tool in page.tools)
                cursor = page.next_cursor
                if cursor is None:
                    break
        except Exception as exc:
            raise self._map_error(exc) from exc
        return tools

    async def call_tool(self, name: str, arguments: JsonObject, meta: JsonObject) -> ToolResult:
        client = await self._connected()
        forwarded = wire.strip_hop_meta(meta)
        try:
            with anyio.fail_after(self._timeout):
                result = await client.call_tool(
                    name, dict(arguments), meta=_request_meta(forwarded)
                )
        except Exception as exc:
            raise self._map_error(exc) from exc
        return wire.tool_result(result)

    def client[L](
        self, server: Server[L] | MCPServer | Transport | StdioServerParameters | str
    ) -> Client:
        """An SDK client for ``server`` with this upstream's timeout and no response cache."""
        return Client(server, read_timeout_seconds=self._timeout, cache=None)

    async def _connected(self) -> Client:
        if self._client is None:
            await self.connect()
        assert self._client is not None
        return self._client

    def _map_error(self, exc: Exception) -> Exception:
        if isinstance(exc, UpstreamError):
            return exc
        if isinstance(exc, TimeoutError):
            return UpstreamTimeout(self.server_id, "timeout")
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("upstream %s failed: %s", self.server_id, type(exc).__name__)
        return UpstreamError(self.server_id, type(exc).__name__)


async def _close_shielded(stack: AsyncExitStack) -> None:
    with anyio.CancelScope(shield=True):
        try:
            await stack.aclose()
        except Exception as exc:  # the connection is already failing; keep the leading error
            logger.debug("closing a failed connection raised %s", type(exc).__name__)


def _request_meta(meta: JsonObject) -> mcp_types.RequestParamsMeta | None:
    if not meta:
        return None
    return cast(mcp_types.RequestParamsMeta, dict(meta))
