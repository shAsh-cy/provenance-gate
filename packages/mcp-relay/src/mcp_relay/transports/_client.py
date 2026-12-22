"""Shared machinery for upstreams reached through the MCP SDK ``Client``.

Responsibility: keep one connection per upstream (``_connection``) and open
another after it is lost, with bounded backoff; list tools page by page within
a bound, call tools with a timeout, pass the request ``_meta`` through, convert
results to ``ToolResult``, and map every failure to a typed relay exception
that carries the exception class name, never upstream text. It must never send
a call twice and must not know how a transport reaches its server.
"""

from __future__ import annotations

import asyncio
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
from mcp.shared.exceptions import MCPError

from mcp_relay import _sdklog, wire
from mcp_relay.errors import UpstreamError, UpstreamTimeout
from mcp_relay.transports._connection import Connection
from mcp_relay.transports._limits import refusal
from mcp_relay.types import JsonObject, ToolDef, ToolResult
from mcp_relay.upstream import UpstreamIdentity

logger = logging.getLogger(__name__)
_sdklog.contain()

MAX_TOOL_PAGES: Final = 64
"""tools/list pages read from one upstream before the listing is cut off."""

DEFAULT_TIMEOUT_SECONDS: Final = 60.0


STDIO_OPEN_SECONDS: Final = 60.0
"""Least time a child process gets to start and answer the handshake."""

OPEN_GRACE_SECONDS: Final = 5.0
CLOSE_SECONDS: Final = 10.0
"""How long ``aclose`` waits before it cancels what is still closing."""

BACKOFF_BASE_SECONDS: Final = 0.5
BACKOFF_MAX_SECONDS: Final = 5.0
MAX_CONNECTIONS: Final = 8
"""Connections of one upstream: one in use, the others lost ones with calls still to
end. Past this the oldest is closed, and past twice this none is opened."""


def backoff_seconds(failures: int) -> float:
    """How long to wait before connecting after ``failures`` in a row. The next
    attempt after one failure is immediate, so one crash costs one call."""
    if failures <= 1:
        return 0.0
    return min(BACKOFF_BASE_SECONDS * 2.0 ** min(failures - 2, 16), BACKOFF_MAX_SECONDS)


class ClientUpstream(ABC):
    """An upstream behind an SDK ``Client``. Subclasses say how to build the client.

    ``connect`` and ``list_tools`` open a connection when there is none, at most
    as often as the backoff allows. ``call_tool`` never does: a call is sent once
    on the connection whose tools were listed, or not at all, and is never sent
    again.
    """

    def __init__(
        self, server_id: str, timeout_seconds: float, open_seconds: float | None = None
    ) -> None:
        """``timeout_seconds`` bounds each answer, ``open_seconds`` (the same unless
        given) each step of the handshake. A list of several pages is one answer."""
        self.server_id = server_id
        self._timeout = timeout_seconds
        self._open_seconds = timeout_seconds if open_seconds is None else open_seconds
        self._connection: Connection | None = None
        self._owned: dict[int, Connection] = {}
        self._epoch = 0
        self._opened_at = 0.0
        self._failures = 0
        self._retry_at = 0.0

    @abstractmethod
    def identity(self) -> UpstreamIdentity: ...

    @abstractmethod
    async def _open(self, stack: AsyncExitStack, connection: Connection) -> Client:
        """Build and enter the client on ``stack``; return it connected.

        Runs in the connection's own task. Report a lost server to
        ``connection.retire``.
        """

    @property
    def epoch(self) -> int | None:
        """Which connection is in use: another number after each reconnect, None
        when there is none."""
        connection = self._connection
        return connection.epoch if connection is not None and connection.usable else None

    async def connect(self) -> None:
        """Connect to the server unless connected. Concurrent callers share one
        attempt, which goes on when a caller is cancelled."""
        connection = self._connection
        if connection is None or not (connection.usable or connection.opening):
            connection = self._connection = self._start()
        await connection.opened.wait()
        if connection.error is not None:
            raise self._map_error(connection.error)
        if not connection.usable:
            raise UpstreamError(self.server_id, "connection lost")

    def _start(self) -> Connection:
        """A new connection in place of a lost one, which may still have calls to end."""
        replaced = self._connection
        if replaced is not None:
            self._count_loss(replaced)
        now = asyncio.get_running_loop().time()
        if now < self._retry_at or len(self._owned) >= 2 * MAX_CONNECTIONS:
            raise UpstreamError(self.server_id, "waiting to reconnect")
        if len(self._owned) >= MAX_CONNECTIONS:
            self._owned[min(self._owned)].close()
        self._epoch += 1
        self._opened_at = now
        connection = Connection(
            self._epoch, self._open, 2 * self._open_seconds + OPEN_GRACE_SECONDS, self._ended
        )
        self._owned[connection.epoch] = connection
        return connection

    def _ended(self, connection: Connection) -> None:
        self._owned.pop(connection.epoch, None)
        if connection is self._connection:
            self._count_loss(connection)

    def _count_loss(self, connection: Connection) -> None:
        """Drop the current connection and set when the next one may be opened."""
        self._connection = None
        now = asyncio.get_running_loop().time()
        healthy = connection.error is None and self._healthy(now - self._opened_at)
        self._failures = 0 if healthy else self._failures + 1
        self._retry_at = now + backoff_seconds(self._failures)
        if connection.error is None:
            logger.warning("upstream %s: connection lost", self.server_id)

    def _healthy(self, lived_seconds: float) -> bool:
        """Whether a connection that opened and lasted this long clears the count of
        failures. A transport whose connections are costly to open asks for more."""
        return True

    async def aclose(self) -> None:
        """Disconnect. Safe from any task."""
        self._connection = None
        self._failures, self._retry_at = 0, 0.0
        owned = tuple(self._owned.values())
        for connection in owned:
            connection.close()
        with anyio.CancelScope(shield=True):
            await _end([connection.task for connection in owned])

    async def __aenter__(self) -> ClientUpstream:
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def list_tools(self) -> list[ToolDef]:
        if self.epoch is None:
            await self.connect()
        connection, client = self._in_use()
        tools: list[ToolDef] = []
        cursor: str | None = None
        try:
            # One deadline for all pages: a server must not buy time with each of them.
            with connection.use(), anyio.fail_after(self._timeout):
                for _ in range(MAX_TOOL_PAGES):
                    page = await client.list_tools(cursor=cursor, cache_mode="refresh")
                    tools.extend(wire.tool_def(tool) for tool in page.tools)
                    cursor = page.next_cursor
                    if cursor is None:
                        break
        except Exception as exc:
            raise self._map_error(exc) from exc
        if connection is not self._connection:
            raise UpstreamError(self.server_id, "connection replaced")
        return tools

    async def call_tool(self, name: str, arguments: JsonObject, meta: JsonObject) -> ToolResult:
        connection, client = self._in_use()
        forwarded = wire.strip_hop_meta(meta)
        try:
            with connection.use(), anyio.fail_after(self._timeout):
                result = await client.call_tool(
                    name, dict(arguments), meta=_request_meta(forwarded)
                )
            return wire.tool_result(result)
        except Exception as exc:
            raise self._map_error(exc) from exc

    def client[L](
        self, server: Server[L] | MCPServer | Transport | StdioServerParameters | str
    ) -> Client:
        """An SDK client for ``server`` with no response cache. Its own timeout is the
        handshake's; ``list_tools`` and ``call_tool`` keep theirs."""
        return Client(server, read_timeout_seconds=self._open_seconds, cache=None)

    def _in_use(self) -> tuple[Connection, Client]:
        connection = self._connection
        if connection is None or not connection.usable or connection.client is None:
            raise UpstreamError(self.server_id, "not connected")
        return connection, connection.client

    def _map_error(self, exc: Exception) -> Exception:
        if isinstance(exc, UpstreamError):
            return exc
        if isinstance(exc, TimeoutError):
            return UpstreamTimeout(self.server_id, "timeout")
        if isinstance(exc, MCPError):
            return refusal(self.server_id, exc)
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("upstream %s failed: %s", self.server_id, type(exc).__name__)
        return UpstreamError(self.server_id, type(exc).__name__)


async def _end(tasks: list[asyncio.Task[None]]) -> None:
    """Wait for ``tasks``, cancelling those that take longer than ``CLOSE_SECONDS``."""
    if not tasks:
        return
    _, late = await asyncio.wait(tasks, timeout=CLOSE_SECONDS)
    for task in late:
        task.cancel()
    if late:
        await asyncio.wait(late, timeout=CLOSE_SECONDS)


def _request_meta(meta: JsonObject) -> mcp_types.RequestParamsMeta | None:
    if not meta:
        return None
    return cast(mcp_types.RequestParamsMeta, dict(meta))
