"""Upstream registry: server ids to upstreams, the aggregated tool list and routing.

Responsibility: hold a fixed, bounded set of upstreams; connect and close
them; fetch every upstream's tool list, let the caller transform each list
(the relay runs the interceptors' ``on_list_tools`` there), and expose one
sorted list under deterministic names: a tool keeps its own name when it is
unique across servers, and every colliding tool is exposed as
``<server_id>.<tool>``. If a prefixed name still collides, every entry under
that name is withheld. Routing maps an exposed name back to
``(server_id, tool)``. Bounds: at most ``MAX_SERVERS`` upstreams and
``MAX_TOOLS_PER_SERVER`` tools from each (the rest are dropped and logged).
An upstream whose list fails is left out of that listing. While a transform
runs, :func:`listing_started` answers when that upstream's listing began, so
an interceptor can order listings that overlap. It must not run interceptors
itself or call tools.
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from types import TracebackType
from typing import Final, Protocol, runtime_checkable

import anyio

from mcp_relay.errors import RegistryError, UpstreamError
from mcp_relay.types import ToolDef
from mcp_relay.upstream import Upstream

logger = logging.getLogger(__name__)

MAX_SERVERS: Final = 64
MAX_TOOLS_PER_SERVER: Final = 512
SERVER_ID_PATTERN: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")

type ListTransform = Callable[[str, Sequence[ToolDef]], list[ToolDef]]

_LISTING_STARTED: Final[ContextVar[float | None]] = ContextVar("listing_started", default=None)


def listing_started() -> float | None:
    """When the listing now being transformed began, on the registry's monotonic
    clock; None outside a transform."""
    return _LISTING_STARTED.get()


@contextmanager
def listing_began(at: float) -> Iterator[None]:
    """Make :func:`listing_started` answer ``at`` inside the block."""
    token = _LISTING_STARTED.set(at)
    try:
        yield
    finally:
        _LISTING_STARTED.reset(token)


@runtime_checkable
class Connectable(Protocol):
    """An upstream that must be connected before use (the SDK-client transports)."""

    async def connect(self) -> None: ...


@dataclass(frozen=True, slots=True)
class Route:
    server_id: str
    tool: str


@dataclass(frozen=True, slots=True)
class ExposedTool:
    """A tool as the downstream client sees it."""

    name: str
    server_id: str
    tool: ToolDef


def expose(lists: Mapping[str, Sequence[ToolDef]]) -> list[ExposedTool]:
    """Deterministic exposed names for every (server, tool), sorted by exposed name."""
    counts = Counter(tool.name for tools in lists.values() for tool in tools)
    entries = [
        ExposedTool(
            name=tool.name if counts[tool.name] == 1 else f"{server_id}.{tool.name}",
            server_id=server_id,
            tool=tool,
        )
        for server_id, tools in sorted(lists.items())
        for tool in tools
    ]
    final = Counter(entry.name for entry in entries)
    clashes = sorted(name for name, n in final.items() if n > 1)
    if clashes:
        logger.warning("withholding %d tool names that collide after prefixing", len(clashes))
    return sorted(
        (entry for entry in entries if final[entry.name] == 1), key=lambda entry: entry.name
    )


def _unique_per_server(server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
    seen: set[str] = set()
    out: list[ToolDef] = []
    for tool in tools:
        if tool.name in seen:
            continue
        seen.add(tool.name)
        out.append(tool)
    if len(out) > MAX_TOOLS_PER_SERVER:
        logger.warning("upstream %s listed more than %d tools", server_id, MAX_TOOLS_PER_SERVER)
    return out[:MAX_TOOLS_PER_SERVER]


class UpstreamRegistry:
    """A fixed set of upstreams. Enter it (``async with``) to connect them all."""

    def __init__(
        self, upstreams: Sequence[Upstream], monotonic: Callable[[], float] = time.monotonic
    ) -> None:
        """``monotonic`` times the start of each listing (see :func:`listing_started`)."""
        if len(upstreams) > MAX_SERVERS:
            raise RegistryError("*", f"more than {MAX_SERVERS} upstreams")
        by_id: dict[str, Upstream] = {}
        for upstream in upstreams:
            if not SERVER_ID_PATTERN.fullmatch(upstream.server_id):
                raise RegistryError(upstream.server_id, "invalid server id")
            if upstream.server_id in by_id:
                raise RegistryError(upstream.server_id, "duplicate server id")
            by_id[upstream.server_id] = upstream
        self._upstreams = dict(sorted(by_id.items()))
        self._by_name: dict[str, ExposedTool] = {}
        self._listed = False
        self._monotonic = monotonic

    @property
    def server_ids(self) -> tuple[str, ...]:
        return tuple(self._upstreams)

    @property
    def listed(self) -> bool:
        """Whether a tool list has been built since startup."""
        return self._listed

    @property
    def exposed(self) -> list[ExposedTool]:
        """The tools of the latest listing, sorted by exposed name."""
        return list(self._by_name.values())

    def get(self, server_id: str) -> Upstream:
        try:
            return self._upstreams[server_id]
        except KeyError as exc:
            raise RegistryError(server_id, "unknown server id") from exc

    def route(self, exposed_name: str) -> Route | None:
        entry = self._by_name.get(exposed_name)
        return None if entry is None else Route(entry.server_id, entry.tool.name)

    def tool(self, exposed_name: str) -> ToolDef | None:
        """The tool definition behind ``exposed_name`` in the latest listing."""
        entry = self._by_name.get(exposed_name)
        return None if entry is None else entry.tool

    async def connect(self) -> None:
        """Connect every upstream that needs it, in server id order."""
        for upstream in self._upstreams.values():
            if isinstance(upstream, Connectable):
                await upstream.connect()

    async def aclose(self) -> None:
        """Close every upstream, in reverse order, even when one fails."""
        for upstream in reversed(self._upstreams.values()):
            try:
                await upstream.aclose()
            except Exception as exc:
                logger.warning("closing %s raised %s", upstream.server_id, type(exc).__name__)

    async def __aenter__(self) -> UpstreamRegistry:
        try:
            await self.connect()
        except BaseException:
            await self.aclose()
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # No cancel scope may wrap aclose: each SDK client exits its own task
        # group, which must be the innermost scope of this task when it does.
        # A wrapping scope breaks that order and leaves the task's cancel state
        # damaged, so the next connect in the same task is cancelled.
        await self.aclose()

    async def fetch(self, server_id: str) -> list[ToolDef]:
        """One upstream's list, bounded and without repeated names, as ``refresh`` sees
        it. Does not change the routes. Raises ``UpstreamError`` when listing fails."""
        tools = await self.get(server_id).list_tools()
        return _unique_per_server(server_id, tools)

    async def refresh(self, transform: ListTransform) -> list[ExposedTool]:
        """Fetch every list concurrently, transform each, and rebuild the routes."""
        lists: dict[str, list[ToolDef]] = {}

        async def fetch(server_id: str) -> None:
            started = self._monotonic()
            try:
                tools = await self.fetch(server_id)
            except UpstreamError as exc:
                logger.warning("listing %s failed: %s", server_id, exc.code)
                return
            with listing_began(started):
                lists[server_id] = transform(server_id, tools)

        async with anyio.create_task_group() as tg:
            for server_id in self._upstreams:
                tg.start_soon(fetch, server_id)
        exposed = expose(lists)
        self._by_name = {entry.name: entry for entry in exposed}
        self._listed = True
        return list(exposed)
