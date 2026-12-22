"""Upstream registry: server ids to upstreams, the aggregated tool list and routing.

Responsibility: hold a fixed, bounded set of upstreams; connect and close
them; fetch every upstream's tool list, let the caller transform each list
(the relay runs the interceptors' ``on_list_tools`` there), and expose one
sorted list. The public name of a tool depends on the configuration alone
(ADR 0080): its own name when one server is configured, and
``<server_id>.<tool>`` when there are more. A server id has no dot, so a name
says which server it belongs to, whichever servers are up, and two servers
never share one. Bounds: at most ``MAX_SERVERS`` upstreams and
``MAX_TOOLS_PER_SERVER`` tools from each (the rest are dropped and logged).

Every upstream is listed by a task of its own, at most one at a time, which
all who need its list share. A client's listing waits for it no longer than
``LISTING_SECONDS`` after it began; then, or when it fails, the last list that
passed the transform is served, and the log says so. A connection carries
calls only once the tools listed on it have passed the transform (``ready``), so
after a reconnect no call precedes the interceptors' check of the list. The
per-server maps hold one entry per configured upstream. While a transform
runs, :func:`listing_started` answers when that upstream's listing began, so
an interceptor can order listings that overlap. It must not run interceptors
itself or call tools.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass
from types import TracebackType
from typing import Final, Protocol, runtime_checkable

import anyio

from mcp_relay.errors import (
    RegistryError,
    RelayError,
    SandboxRefusedError,
    UpstreamError,
    UpstreamTimeout,
)
from mcp_relay.types import ToolDef
from mcp_relay.upstream import Upstream

logger = logging.getLogger(__name__)

MAX_SERVERS: Final = 64
MAX_TOOLS_PER_SERVER: Final = 512
LISTING_SECONDS: Final = 3.0
"""How long one server may delay a client's listing. Clients that give up after 5 s must
get the tools of the other servers, on a busy machine too."""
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


@runtime_checkable
class Reconnecting(Protocol):
    """An upstream that may replace its connection. ``epoch`` tells connections
    apart and is None while there is none."""

    @property
    def epoch(self) -> int | None: ...


def _nothing_expected(server_id: str) -> Sequence[ToolDef]:
    return ()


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
    """Every tool under its public name, sorted by it. ``lists`` has an entry for every
    configured server, also for one with no tools to show: the number of servers
    decides the form of the names."""
    prefixed = len(lists) > 1
    entries = (
        ExposedTool(f"{server_id}.{tool.name}" if prefixed else tool.name, server_id, tool)
        for server_id, tools in lists.items()
        for tool in tools
    )
    return sorted(entries, key=lambda entry: entry.name)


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
        self,
        upstreams: Sequence[Upstream],
        monotonic: Callable[[], float] = time.monotonic,
        expected: Callable[[str], Sequence[ToolDef]] = _nothing_expected,
    ) -> None:
        """``monotonic`` times the start of each listing (see :func:`listing_started`).
        ``expected`` gives the tools of a server that has not been listed since the
        start, as a client may see them: they are listed until the server answers, and
        a call to one waits for that server."""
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
        self._reconnecting = {
            server_id: upstream
            for server_id, upstream in self._upstreams.items()
            if isinstance(upstream, Reconnecting)
        }
        self._expected = expected
        self._lists: dict[str, dict[str, ToolDef]] = {}
        self._refused: set[str] = set()
        self._checked: dict[str, int] = {}
        self._listings: dict[str, _Listing] = {}
        self._connecting: set[asyncio.Task[None]] = set()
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
        """The last checked tools of every server, sorted by exposed name. A server not
        listed yet shows its expected tools; one whose latest list the transform
        refused shows none."""
        return expose({server_id: self._shown(server_id) for server_id in self._upstreams})

    def _shown(self, server_id: str) -> Sequence[ToolDef]:
        if server_id in self._refused:
            return ()
        known = self._lists.get(server_id)
        return self._reserved(server_id) if known is None else tuple(known.values())

    def get(self, server_id: str) -> Upstream:
        try:
            return self._upstreams[server_id]
        except KeyError as exc:
            raise RegistryError(server_id, "unknown server id") from exc

    def parse(self, exposed_name: str) -> Route | None:
        """The server and tool a name stands for, whether the tool exists or not. None
        when no configured server can have it."""
        if len(self._upstreams) == 1:
            return Route(next(iter(self._upstreams)), exposed_name)
        server_id, dot, tool = exposed_name.partition(".")
        return Route(server_id, tool) if dot and server_id in self._upstreams else None

    def route(self, exposed_name: str) -> Route | None:
        """Where a call to ``exposed_name`` goes. None for a tool its server did not
        list."""
        named = self.parse(exposed_name)
        if named is None:
            return None
        known = self._lists.get(named.server_id)
        if known is None:
            expected = self._reserved(named.server_id)
            return named if any(tool.name == named.tool for tool in expected) else None
        return named if named.tool in known else None

    def seen(self, server_id: str) -> bool:
        """Whether a list of ``server_id`` has passed the transform since the start."""
        return server_id in self._lists

    def tool(self, exposed_name: str) -> ToolDef | None:
        """The tool definition behind ``exposed_name`` in its server's last list."""
        named = self.parse(exposed_name)
        return None if named is None else self._lists.get(named.server_id, {}).get(named.tool)

    async def start(self) -> None:
        """Begin to connect every upstream and return at once. The log names a server
        that cannot be reached; its tools are refused until a later listing or call
        connects it."""
        for server_id, upstream in self._upstreams.items():
            if isinstance(upstream, Connectable):
                task = asyncio.create_task(_connect_or_warn(server_id, upstream), context=Context())
                self._connecting.add(task)
                task.add_done_callback(self._connecting.discard)

    async def connect(self) -> None:
        """Connect every upstream that needs it, at the same time. Raises on failure."""
        try:
            async with anyio.create_task_group() as tg:
                for upstream in self._upstreams.values():
                    if isinstance(upstream, Connectable):
                        tg.start_soon(_connect, upstream)
        except ExceptionGroup as group:
            raise group.exceptions[0] from group

    async def aclose(self) -> None:
        """Close every upstream at the same time, begun in reverse order, even when one
        fails, and end what is still being connected or listed."""
        tasks = [*(listing.task for listing in self._listings.values()), *self._connecting]
        for task in tasks:
            task.cancel()
        async with anyio.create_task_group() as tg:
            for upstream in reversed(self._upstreams.values()):
                tg.start_soon(_close, upstream)
        if tasks:
            await asyncio.wait(tasks)
            self._listings.clear()  # a task cancelled before it ran is still in there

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
        await self.aclose()

    async def fetch(self, server_id: str) -> list[ToolDef]:
        """One upstream's list, bounded and without repeated names, as ``refresh`` sees
        it. Does not change the routes. Raises ``UpstreamError`` when listing fails."""
        tools = await self.get(server_id).list_tools()
        return _unique_per_server(server_id, tools)

    def ready(self, server_id: str) -> bool:
        """Whether calls may be sent to ``server_id``: the tools of the connection now
        in use have passed the transform (always, for an upstream that never
        reconnects)."""
        upstream = self._reconnecting.get(server_id)
        if upstream is None:
            return True
        epoch = upstream.epoch
        return epoch is not None and epoch == self._checked.get(server_id)

    def checked(self, server_id: str) -> Upstream:
        """The upstream to send a call to. Raises ``UpstreamError`` unless ``ready``."""
        upstream = self.get(server_id)
        if not self.ready(server_id):
            raise UpstreamError(server_id, "tools not checked on this connection")
        return upstream

    async def ensure(self, server_id: str, transform: ListTransform) -> None:
        """Make ``server_id`` ``ready`` and its tools known: connect it if needed, list
        its tools and transform them. Raises ``RelayError`` when that fails. Waits for
        no other server."""
        if self._usable(server_id):
            return
        joined = self._listings.get(server_id)
        if joined is not None:
            # It may have begun on a connection that is gone, so its failure is not ours.
            await asyncio.wait([joined.task])
            if self._usable(server_id):
                return
        failure = await _outcome(self._listing(server_id, transform).task)
        if failure is not None:
            raise failure

    def _usable(self, server_id: str) -> bool:
        return server_id in self._lists and self.ready(server_id)

    async def refresh(self, transform: ListTransform) -> list[ExposedTool]:
        """List every server at the same time and transform each list; the exposed tools.

        A server that fails, or whose listing began more than ``LISTING_SECONDS`` ago,
        appears with its last list that passed the transform. Its listing goes on:
        ``changed`` tells when it brings something else.
        """
        listings = {s: self._listing(s, transform) for s in self._upstreams}
        async with anyio.create_task_group() as tg:
            for server_id, listing in listings.items():
                tg.start_soon(self._await_listing, server_id, listing)
        self._listed = True
        return self.exposed

    async def changed(self, shown: list[ExposedTool]) -> bool:
        """Wait while listings are in progress. True as soon as one brings anything but
        ``shown``, False when all have ended without that."""
        while self.exposed == shown:
            if not self._listings:
                return False
            tasks = [listing.task for listing in self._listings.values()]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return True

    async def _await_listing(self, server_id: str, listing: _Listing) -> None:
        left = listing.began + LISTING_SECONDS - asyncio.get_running_loop().time()
        done, _ = await asyncio.wait([listing.task], timeout=max(left, 0.0))
        failure = await _outcome(listing.task) if done else None
        if done and failure is None:
            return
        shown = bool(self._shown(server_id))
        logger.warning(
            "listing %s: %s; %s",
            server_id,
            "no answer yet" if failure is None else failure.code,
            "its last checked tools are shown, not refreshed" if shown else "it shows no tools",
        )

    def _listing(self, server_id: str, transform: ListTransform) -> _Listing:
        """The listing of ``server_id`` in progress, or a new one."""
        listing = self._listings.get(server_id)
        if listing is None:
            # An empty context: the task may outlive the request that asked for it.
            task = asyncio.create_task(self._relist(server_id, transform), context=Context())
            listing = _Listing(task, asyncio.get_running_loop().time())
            self._listings[server_id] = listing
        return listing

    async def _relist(self, server_id: str, transform: ListTransform) -> RelayError | None:
        """List one server and keep the result. Returns what went wrong."""
        try:
            started = self._monotonic()
            tools = await self.fetch(server_id)
            # No await from here on: the connection that listed is the one marked.
            upstream = self._reconnecting.get(server_id)
            epoch = None if upstream is None else upstream.epoch
            self._refused.add(server_id)
            with listing_began(started):
                self._lists[server_id] = {t.name: t for t in transform(server_id, tools)}
            self._refused.discard(server_id)
            if epoch is not None:
                self._checked[server_id] = epoch
        except RelayError as exc:
            return exc
        except Exception as exc:
            logger.error("listing %s raised %s", server_id, type(exc).__name__)
            return UpstreamError(server_id, type(exc).__name__)
        finally:
            self._listings.pop(server_id, None)
        return None

    def _reserved(self, server_id: str) -> Sequence[ToolDef]:
        try:
            return self._expected(server_id)
        except Exception as exc:
            logger.warning("expected tools of %s: %s", server_id, type(exc).__name__)
            return ()


@dataclass(frozen=True, slots=True)
class _Listing:
    """One server's listing in progress. The task never raises, except when cancelled."""

    task: asyncio.Task[RelayError | None]
    began: float


async def _outcome(task: asyncio.Task[RelayError | None]) -> RelayError | None:
    """What ``task`` returned. Cancelling the caller does not cancel it."""
    await asyncio.wait([task])
    return UpstreamError("*", "relay closed") if task.cancelled() else task.result()


async def _connect(upstream: Connectable) -> None:
    await upstream.connect()


async def _close(upstream: Upstream) -> None:
    try:
        await upstream.aclose()
    except Exception as exc:
        logger.warning("closing %s raised %s", upstream.server_id, type(exc).__name__)


async def _connect_or_warn(server_id: str, upstream: Connectable) -> None:
    try:
        await upstream.connect()
    except asyncio.CancelledError:
        logger.warning(
            "server %s was not ready when the relay stopped. If it should have been, "
            "check its transport settings",
            server_id,
        )
        raise
    except Exception as exc:
        logger.warning(
            "server %s cannot be reached: %s. Going on without it: its tools are refused. "
            "Check its transport settings; the next call or listing tries again",
            server_id,
            _why(exc),
        )


def _why(exc: Exception) -> str:
    """The failure in words: no class name, and nothing the server sent."""
    if isinstance(exc, SandboxRefusedError):
        return "this host lacks what its sandbox needs (" + ", ".join(exc.missing) + ")"
    if isinstance(exc, UpstreamTimeout):
        return "it did not answer in time"
    if isinstance(exc, UpstreamError) and " " in exc.detail:
        return exc.detail
    return "it ended, or refused the connection"
