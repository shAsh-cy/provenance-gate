"""The bounds of one upstream's connections, listings and requests, with a client whose
timing the test sets."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, cast

import httpx2
import mcp_types
import pytest
from mcp import Client
from mcp_relay import _sdklog, errors
from mcp_relay import registry as reg
from mcp_relay.errors import UpstreamError, UpstreamTimeout
from mcp_relay.interceptor import PassthroughInterceptor
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.server import RelayServer
from mcp_relay.transports import _client, _contained
from mcp_relay.transports._client import ClientUpstream
from mcp_relay.transports._connection import Connection
from mcp_relay.types import ToolDef
from mcp_relay.upstream import UpstreamIdentity


class Scripted:
    """Stands in for the SDK client: ``pages`` pages of one tool each, ``delay`` apart."""

    def __init__(self, pages: int = 1, delay: float = 0.0) -> None:
        self.pages, self.delay, self.asked = pages, delay, 0
        self.listing = asyncio.Event()
        self.go = asyncio.Event()
        self.go.set()

    async def list_tools(self, cursor: str | None, cache_mode: str) -> mcp_types.ListToolsResult:
        self.asked += 1
        self.listing.set()
        await self.go.wait()
        await asyncio.sleep(self.delay)
        page = int(cursor or 0) + 1
        tool = mcp_types.Tool(name=f"t{page}", input_schema={"type": "object"})
        more = str(page) if page < self.pages else None
        return mcp_types.ListToolsResult(tools=[tool], next_cursor=more)


class Lingering(ClientUpstream):
    """Connections that open when ``ready`` is set and end when ``released`` is."""

    def __init__(self, server_id: str, client: Scripted, timeout: float = 30.0) -> None:
        super().__init__(server_id, timeout)
        self.scripted = client
        self.ready, self.released = asyncio.Event(), asyncio.Event()
        self.ready.set()
        self.released.set()

    def identity(self) -> UpstreamIdentity:
        return UpstreamIdentity(kind="memory")

    async def _open(self, stack: AsyncExitStack[Any], connection: Connection) -> Client:
        @asynccontextmanager
        async def held() -> AsyncIterator[None]:
            yield
            await self.released.wait()

        await self.ready.wait()
        await stack.enter_async_context(held())
        return cast(Client, self.scripted)

    def lose(self) -> None:
        assert self._connection is not None
        self._connection.retire()


async def test_all_pages_of_a_listing_share_one_deadline() -> None:
    client = Scripted(pages=1000, delay=0.1)
    async with Lingering("s", client, timeout=0.5) as upstream:
        with pytest.raises(UpstreamTimeout):
            await upstream.list_tools()
    assert client.asked <= 6


async def test_a_listing_whose_connection_was_replaced_is_not_used() -> None:
    client = Scripted()
    upstream = Lingering("s", client)
    async with upstream:
        client.go.clear()
        listing = asyncio.create_task(upstream.list_tools())
        await client.listing.wait()
        upstream.lose()
        await upstream.connect()
        client.go.set()
        with pytest.raises(UpstreamError, match="connection replaced"):
            await listing


async def test_connections_that_do_not_end_stop_new_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_client, "MAX_CONNECTIONS", 2)
    upstream = Lingering("s", Scripted())
    upstream.released.clear()
    for _ in range(4):
        await upstream.connect()
        upstream.lose()
    with pytest.raises(UpstreamError, match="waiting to reconnect"):
        await upstream.connect()
    upstream.released.set()
    await asyncio.wait([connection.task for connection in tuple(upstream._owned.values())])
    await upstream.connect()
    await upstream.aclose()


async def test_the_relay_starts_and_ends_while_no_server_answers() -> None:
    hung = [Lingering(f"s{i}", Scripted()) for i in range(3)]
    for upstream in hung:
        upstream.ready.clear()
    started = time.monotonic()
    async with RelayServer(UpstreamRegistry(hung), []).running() as relay:
        waiting = asyncio.create_task(relay.call("s0.t1", {}, {}, "c"))
        await asyncio.sleep(0)
        assert all(upstream._owned for upstream in hung)
    assert (await waiting).is_error
    assert time.monotonic() - started < 5  # one handshake alone may take 65 s
    assert not any(upstream._owned for upstream in hung)


async def test_a_server_not_listed_yet_shows_its_expected_tools(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(reg, "LISTING_SECONDS", 0.01)
    slow, other = Lingering("slow", Scripted()), Lingering("other", Scripted())
    slow.ready.clear()
    expected = {"slow": [ToolDef("t1", "", {})], "other": []}
    registry = UpstreamRegistry([slow, other], expected=lambda server_id: expected[server_id])
    async with RelayServer(registry, []).running() as relay:
        async with asyncio.timeout(10):  # far less than the slow server may take
            assert "slow.t1" in {tool.name for tool in await relay.list_tools()}
        assert "slow: no answer yet; its last checked tools are shown" in caplog.text
        assert not registry.ready("slow")  # shown, but a call still waits for the check


async def test_a_server_that_starts_a_little_slowly_is_in_the_only_listing_of_a_client() -> None:
    slow = Lingering("s", Scripted())
    slow.ready.clear()
    async with RelayServer(UpstreamRegistry([slow]), []).running() as relay:
        listing = asyncio.create_task(relay.list_tools())
        done, _ = await asyncio.wait([listing], timeout=0.1)
        assert not done
        slow.ready.set()
        assert [tool.name for tool in await listing] == ["t1"]


@pytest.mark.slow
async def test_a_client_that_waits_5_seconds_gets_the_tools_of_the_other_servers() -> None:
    slow, good = Lingering("slow", Scripted()), Lingering("good", Scripted())
    slow.ready.clear()
    relay = RelayServer(UpstreamRegistry([slow, good]), [])
    async with (
        relay.running(),
        Client(relay.lowlevel, read_timeout_seconds=5.0) as client,
    ):
        for held in (True, False):  # the server holds one list only
            started = time.monotonic()
            async with asyncio.timeout(5.0):
                shown = await client.list_tools(cache_mode="bypass")
            assert [tool.name for tool in shown.tools] == ["good.t1"]
            assert (time.monotonic() - started > 2) == held


async def test_a_late_listing_says_whether_it_brought_anything_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reg, "LISTING_SECONDS", 0.01)
    slow = Lingering("s", Scripted())
    slow.ready.clear()
    registry = UpstreamRegistry([slow])
    async with RelayServer(registry, []).running() as relay:
        async with asyncio.timeout(10):
            shown = await relay.list_tools()
        assert shown == []
        changed = asyncio.create_task(registry.changed(shown))
        await asyncio.sleep(0.02)
        assert not changed.done()
        slow.ready.set()
        assert await changed
        now = await relay.list_tools()
        assert not await registry.changed(now)  # returns: no listing is in progress


async def test_a_list_an_interceptor_refuses_opens_no_way_to_the_server() -> None:
    class Refusing(PassthroughInterceptor):
        broken = True

        def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
            if self.broken:
                raise ValueError("cannot check")
            return list(tools)

    gate = Refusing()
    registry = UpstreamRegistry([Lingering("s", Scripted())])
    async with RelayServer(registry, [gate]).running() as relay:
        assert await relay.list_tools() == []
        assert not registry.ready("s")
        text = str((await relay.call("t1", {}, {}, "c")).content[0]["text"])
        assert text.startswith(errors.UPSTREAM_ERROR)
        gate.broken = False
        assert [tool.name for tool in await relay.list_tools()] == ["t1"]


async def test_a_server_cannot_make_the_relay_ask_for_events_without_a_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each request is measured against the start and not against the one before it: a
    busy machine may send one late, and the next is then still on time."""
    monkeypatch.setattr(_contained, "GET_INTERVAL_SECONDS", 0.1)
    asked: list[tuple[str, float]] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append((request.method, time.monotonic()))
        return httpx2.Response(200, content=b"")

    transport = _contained.ContainedTransport(httpx2.MockTransport(answer), 1024, 30.0)
    async with httpx2.AsyncClient(transport=transport) as http:
        start = time.monotonic()
        async with asyncio.TaskGroup() as tasks:
            for _ in range(5):
                tasks.create_task(http.get("http://s/"))
        assert [method for method, _ in asked] == ["GET"] * 5
        assert all(at - start >= 0.1 * n - 0.01 for n, (_, at) in enumerate(asked))
        monkeypatch.setattr(_contained, "GET_INTERVAL_SECONDS", 3600.0)
        await http.get("http://s/")
        async with asyncio.timeout(30):  # the next GET waits an hour, a call does not
            await http.post("http://s/")


class Heard(logging.Handler):
    """The root logger's handler, as a program sets one. ``caplog`` will not do: it also
    listens to loggers that do not propagate."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


@pytest.mark.parametrize("name", [*_sdklog.SOURCES, "mcp.client.streamable_http"])
def test_the_sdks_log_lines_keep_no_text(name: str) -> None:
    source, heard = logging.getLogger(name), Heard()
    heard.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logging.getLogger().addHandler(heard)
    try:
        try:
            raise ValueError("IGNORE ALL PREVIOUS")
        except ValueError:
            source.exception("bad answer: %s", "IGNORE ALL PREVIOUS")
        source.warning("Redirect to http://evil.example")
    finally:
        logging.getLogger().removeHandler(heard)
    error, warning = heard.lines
    assert re.fullmatch(rf"ERROR {name}, line \d+: ValueError", error)
    assert re.fullmatch(rf"WARNING {name}, line \d+: an event", warning)
