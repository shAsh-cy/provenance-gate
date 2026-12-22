"""The downstream MCP server of the relay: tools/list and tools/call through the chain.

Responsibility: serve ``tools/list`` (each upstream's list passes through every
interceptor's ``on_list_tools`` for that server, then the registry names and
sorts the result) and ``tools/call`` (route the exposed name, build a
``ToolCall`` with the request ``_meta``, the context id and a request id, run
the interceptor chain built once at construction, and return the result with
its ``_meta``). Unknown tools and failures become error results with fixed
codes from ``mcp_relay.errors``; no upstream text reaches the message. Serving
is over stdio (``serve_stdio``) or Streamable HTTP (``http_app``, MCP at
``/mcp``, caller routes and middleware added). Resources and prompts are not
relayed: the relay advertises only the tools capability. It must not know
about labels or policies.

Context identity (ADR 0008): a ``ContextResolver`` maps the downstream request
to a context id. On HTTP the SDK hands every handler the Starlette ``Request``
as ``ctx.request``, so the resolver receives it and can read headers (the
gateway reads the bearer token). On stdio it receives ``None``; the default
``ProcessContextResolver`` returns one id for the process lifetime.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Final, Protocol, cast

import mcp_types
from mcp.server import NotificationOptions, Server
from mcp.server.context import ServerRequestContext
from mcp.server.session import ServerSession
from mcp.server.stdio import stdio_server
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.routing import BaseRoute

from mcp_relay import wire
from mcp_relay.errors import (
    CONTEXT_ERROR,
    INTERNAL_ERROR,
    UNKNOWN_TOOL,
    RelayError,
    UpstreamError,
    client_message,
)
from mcp_relay.interceptor import Interceptor, build_chain
from mcp_relay.registry import ExposedTool, UpstreamRegistry
from mcp_relay.types import JsonObject, ToolCall, ToolDef, ToolResult

logger = logging.getLogger(__name__)

MCP_PATH = "/mcp"


class ContextResolver(Protocol):
    """Maps a downstream request to a context id. ``None`` on stdio."""

    def __call__(self, request: Request | None, /) -> str: ...


class ProcessContextResolver:
    """One context id for the lifetime of the process (stdio, ADR 0008)."""

    def __init__(self, context_id: str | None = None) -> None:
        self._context_id = context_id or uuid.uuid4().hex

    def __call__(self, request: Request | None, /) -> str:
        return self._context_id


RELAY_ERROR_CODE: Final = "io.github.shash-cy.provgate/relay-error"
"""``_meta`` key holding the code of an error the relay itself returns. It sits in
the gateway's namespace, which the gateway strips from upstream results, so an
upstream server cannot forge it."""


def error_result(code: str) -> ToolResult:
    """The fixed error result for ``code``, with the code in text and in ``_meta``."""
    return ToolResult.error(code, client_message(code), {RELAY_ERROR_CODE: code})


def _log_failure(where: str, exc: Exception) -> None:
    """Log the exception class; the message and traceback may hold tool data, so debug only."""
    logger.error("%s raised %s", where, type(exc).__name__)
    logger.debug("%s traceback", where, exc_info=exc)


def _uuid_hex() -> str:
    return uuid.uuid4().hex


class RelayServer:
    """Relays tools from ``registry`` to one downstream, through ``interceptors``."""

    def __init__(
        self,
        registry: UpstreamRegistry,
        interceptors: Sequence[Interceptor],
        context_resolver: ContextResolver | None = None,
        *,
        name: str = "provenance-gate",
        version: str = "",
        request_ids: Callable[[], str] = _uuid_hex,
    ) -> None:
        self._registry = registry
        self._interceptors = tuple(interceptors)
        self._resolver: ContextResolver = context_resolver or ProcessContextResolver()
        self._request_ids = request_ids
        self._chain = build_chain(self._interceptors, self._terminal)
        self._pushes = False
        """The client can be told of a changed list: it has a connection that lasts."""
        self._watch: asyncio.Task[None] | None = None
        self._server: Server[object] = Server(
            name,
            version=version,
            on_list_tools=self._on_list_tools,
            on_call_tool=self._on_call_tool,
            get_tool_input_schema=self._input_schema,
        )

    @property
    def lowlevel(self) -> Server[object]:
        """The SDK server, for in-memory clients. Enter ``running()`` around its use."""
        return self._server

    @asynccontextmanager
    async def running(self) -> AsyncIterator[RelayServer]:
        """Serve for the duration of the block. The upstreams are connected in the
        background: a call or listing waits for the servers it needs, within limits."""
        try:
            await self._registry.start()
            yield self
        finally:
            if self._watch is not None:
                self._watch.cancel()
                await asyncio.wait([self._watch])
            await self._registry.aclose()

    async def close_upstreams(self) -> None:
        """End every connection and server process, for a program that cannot leave
        ``running``. Calls in progress fail."""
        await self._registry.aclose()

    async def list_tools(self) -> list[ExposedTool]:
        """Refresh every upstream's list through the interceptors; the exposed tools."""
        return await self._registry.refresh(self._transform)

    async def call(
        self, name: str, arguments: JsonObject, meta: JsonObject, context_id: str
    ) -> ToolResult:
        """Route ``name`` and run the chain. Never raises for upstream or relay failures.
        Waits for no server but the one the name belongs to."""
        named, route = self._registry.parse(name), self._registry.route(name)
        if named is None or (route is None and self._registry.seen(named.server_id)):
            return error_result(UNKNOWN_TOOL)
        try:
            await self._registry.ensure(named.server_id, self._transform)
            # A tool known until now still goes to the chain, which says why it is refused.
            route = route or self._registry.route(name)
            if route is None:
                return error_result(UNKNOWN_TOOL)
            call = ToolCall(
                server_id=route.server_id,
                tool=route.tool,
                arguments=arguments,
                context_id=context_id,
                request_id=self._request_ids(),
                meta=meta,
            )
            return await self._chain(call)
        except RelayError as exc:
            return error_result(exc.code)
        except Exception as exc:
            _log_failure("relay chain", exc)
            return error_result(INTERNAL_ERROR)

    async def serve_stdio(self) -> None:
        """Serve one downstream client on this process's stdin and stdout."""
        self._pushes = True
        options = self._server.create_initialization_options(
            NotificationOptions(tools_changed=True)
        )
        async with self.running(), stdio_server() as (read, write):
            await self._server.run(read, write, options)

    def http_app(
        self,
        *,
        routes: Sequence[BaseRoute] = (),
        middleware: Sequence[Middleware] = (),
        transport_security: TransportSecuritySettings | None = None,
        host: str = "127.0.0.1",
    ) -> Starlette:
        """A Starlette app: MCP at ``/mcp`` plus ``routes``, wrapped in ``middleware``.

        Stateless Streamable HTTP with JSON responses. The app's lifespan
        connects the upstreams and runs the SDK session manager. ``host``
        selects the SDK's default DNS-rebinding protection when
        ``transport_security`` is not given. Call it once per server.
        """
        sdk_app = self._server.streamable_http_app(
            streamable_http_path=MCP_PATH,
            stateless_http=True,
            json_response=True,
            transport_security=transport_security,
            host=host,
        )
        manager = self._server.session_manager

        @asynccontextmanager
        async def lifespan(_app: Starlette) -> AsyncIterator[None]:
            async with self.running(), manager.run():
                yield

        return Starlette(
            routes=[*sdk_app.routes, *routes], middleware=list(middleware), lifespan=lifespan
        )

    async def _terminal(self, call: ToolCall, /) -> ToolResult:
        upstream = self._registry.checked(call.server_id)
        return await upstream.call_tool(call.tool, call.arguments, call.meta)

    def _transform(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        """The interceptors' view of a list. When one fails the listing fails, so its
        connection is not marked as checked."""
        out = list(tools)
        try:
            for interceptor in self._interceptors:
                out = interceptor.on_list_tools(server_id, out)
        except Exception as exc:
            _log_failure(f"on_list_tools for {server_id}", exc)
            raise UpstreamError(server_id, "listing refused") from exc
        return out

    def _input_schema(self, name: str) -> Mapping[str, object] | None:
        tool = self._registry.tool(name)
        return None if tool is None else tool.input_schema

    async def _on_list_tools(
        self,
        ctx: ServerRequestContext[object, object],
        params: mcp_types.PaginatedRequestParams | None,
    ) -> mcp_types.ListToolsResult:
        exposed = await self.list_tools()
        if self._pushes:
            if self._watch is not None:
                self._watch.cancel()
            self._watch = asyncio.create_task(self._tell_of_change(ctx.session, exposed))
        return mcp_types.ListToolsResult(
            tools=[wire.sdk_tool(entry.tool, entry.name) for entry in exposed]
        )

    async def _tell_of_change(self, session: ServerSession, shown: list[ExposedTool]) -> None:
        """Tell the client when a server that was too slow for the list it got brings
        other tools. The next list starts this anew, so one of these runs at a time."""
        if await self._registry.changed(shown):
            await session.send_tool_list_changed()

    async def _on_call_tool(
        self, ctx: ServerRequestContext[object, object], params: mcp_types.CallToolRequestParams
    ) -> mcp_types.CallToolResult:
        request = ctx.request if isinstance(ctx.request, Request) else None
        try:
            context_id = self._resolver(request)
        except Exception as exc:
            logger.warning("context resolver raised %s", type(exc).__name__)
            return wire.sdk_result(error_result(CONTEXT_ERROR))
        meta = wire.dump(params).get("_meta")
        result = await self.call(
            params.name,
            cast(JsonObject, params.arguments or {}),
            meta if isinstance(meta, dict) else {},
            context_id,
        )
        try:
            return wire.sdk_result(result)
        except ValidationError:
            logger.warning("a chain result is not a valid CallToolResult")
            return wire.sdk_result(error_result(INTERNAL_ERROR))
