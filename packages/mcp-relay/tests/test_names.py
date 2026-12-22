"""A public name belongs to one server for good, and a hung server delays nobody else
(ADR 0080)."""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay import errors
from mcp_relay import registry as reg
from mcp_relay.errors import UpstreamError
from mcp_relay.interceptor import CallNext, PassthroughInterceptor
from mcp_relay.registry import ExposedTool, UpstreamRegistry
from mcp_relay.server import RelayServer
from mcp_relay.transports import StdioUpstream
from mcp_relay.types import JsonObject, ToolCall, ToolDef, ToolResult
from mcp_relay.upstream import UpstreamIdentity

SERVERS = ("a", "b", "c")
TOOLS = ("x", "y", "a.x", "b.x", "b.c.y")


class Moody:
    """An upstream that lists at once, never, or not at all, as told. A call answers with
    the server's own id."""

    def __init__(self, server_id: str) -> None:
        self.server_id = server_id
        self.mood = "up"
        self.tools: tuple[str, ...] = ("x",)
        self.moved = asyncio.Event()

    def turn(self, mood: str) -> None:
        self.mood = mood
        self.moved.set()
        self.moved = asyncio.Event()

    async def _settle(self) -> None:
        while self.mood == "hung":
            await self.moved.wait()
        if self.mood == "down":
            raise UpstreamError(self.server_id, "down")

    def identity(self) -> UpstreamIdentity:
        return UpstreamIdentity(kind="memory")

    async def list_tools(self) -> list[ToolDef]:
        await self._settle()
        return [ToolDef(name, "", {"type": "object"}) for name in self.tools]

    async def call_tool(self, name: str, arguments: JsonObject, meta: JsonObject) -> ToolResult:
        await self._settle()
        return ToolResult(content=[{"type": "text", "text": f"{self.server_id} {name}"}])

    async def aclose(self) -> None:
        return None


class Gate(PassthroughInterceptor):
    """Shows and lets through only the tools that are not blocked, as the pin gate does,
    and keeps that over a restart."""

    def __init__(self) -> None:
        self.blocked: set[tuple[str, str]] = set()

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return [tool for tool in tools if (server_id, tool.name) not in self.blocked]

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        if (call.server_id, call.tool) in self.blocked:
            return ToolResult(content=[{"type": "text", "text": "refused"}], is_error=True)
        return await call_next(call)


SERVER = st.sampled_from(SERVERS)
EVENTS = st.lists(
    st.one_of(
        st.tuples(st.sampled_from(["up", "hung", "down"]), SERVER, st.just(())),
        st.tuples(
            st.sampled_from(["tools", "drop", "return"]),
            SERVER,
            st.lists(st.sampled_from(TOOLS), unique=True),
        ),
        st.tuples(st.just("list"), st.just(""), st.just(())),
        st.tuples(st.just("restart"), st.just(""), st.just(())),
    ),
    max_size=12,
)


@given(EVENTS)
def test_no_order_of_events_gives_a_name_to_another_server(
    events: list[tuple[str, str, list[str]]],
) -> None:
    asyncio.run(_replay(events))


HELD: list[str] = []


async def listed_in_time(relay: RelayServer) -> list[ExposedTool]:
    """Fails instead of waiting as long as a hung server does; sooner when it has failed
    before, so that Hypothesis finds the shortest example quickly."""
    try:
        return await asyncio.wait_for(relay.list_tools(), 0.2 if HELD else 30)
    except TimeoutError:
        HELD.append("failed")
        pytest.fail("a server that does not answer holds the listing of the client")


async def _replay(events: list[tuple[str, str, list[str]]]) -> None:
    upstreams = {server_id: Moody(server_id) for server_id in SERVERS}
    owners: dict[str, str] = {}
    gate = Gate()

    def approved(server_id: str) -> list[ToolDef]:
        tools = [ToolDef(name, "", {"type": "object"}) for name in upstreams[server_id].tools]
        return gate.on_list_tools(server_id, tools)

    async def check(relay: RelayServer) -> None:
        for shown in await listed_in_time(relay):
            told = f"{shown.server_id} {shown.tool.name}"
            assert owners.setdefault(shown.name, told) == told
        for name, told in owners.items():
            server = upstreams[told.partition(" ")[0]]
            if server.mood != "hung":  # a call to a hung server waits, as it should
                async with asyncio.timeout(10):
                    result = await relay.call(name, {}, {}, "c")
                answer = str(result.content[0]["text"])
                assert answer == told or result.is_error
                if server.mood == "down":
                    assert result.is_error

    def start() -> RelayServer:
        registry = UpstreamRegistry(list(upstreams.values()), expected=approved)
        return RelayServer(registry, [gate])

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(reg, "LISTING_SECONDS", 0.005)
        relay = start()
        for kind, server_id, tools in [*events, ("list", "", [])]:
            if kind == "tools":
                upstreams[server_id].tools = tuple(tools)
            elif kind == "drop":
                gate.blocked |= {(server_id, tool) for tool in tools}
            elif kind == "return":
                gate.blocked -= {(server_id, tool) for tool in tools}
            elif kind == "restart":
                await relay._registry.aclose()
                relay = start()
            elif kind == "list":
                await check(relay)
            else:
                upstreams[server_id].turn(kind)
        await relay._registry.aclose()


def faulty(server_id: str, root: Path) -> StdioUpstream:
    names = ("FAULTY_JOURNAL", "FAULTY_RESUME", "FAULTY_FROZEN")
    return StdioUpstream(
        server_id,
        sys.executable,
        ["-m", "mcp_relay.testservers.faulty_stdio"],
        env=[(name, str(root / f"{server_id}-{name}")) for name in names],
        timeout_seconds=120.0,
    )


@asynccontextmanager
async def pair(root: Path) -> AsyncIterator[RelayServer]:
    registry = UpstreamRegistry([faulty("bad", root), faulty("good", root)])
    async with RelayServer(registry, []).running() as relay:
        yield relay


async def names(relay: RelayServer) -> set[str]:
    return {tool.name for tool in await listed_in_time(relay)}


async def slowest_call(relay: RelayServer, count: int = 20) -> float:
    slowest = 0.0
    for _ in range(count):
        started = time.monotonic()
        assert not (await relay.call("good.ok", {}, {}, "c")).is_error
        slowest = max(slowest, time.monotonic() - started)
    return slowest


@pytest.mark.e2e
@pytest.mark.slow
@pytest.mark.parametrize("fault", ["stuck", "deaf"])
async def test_a_hung_server_delays_one_listing_and_no_call(
    tmp_path: Path, fault: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The limits here are far below the 120 s the hung server has for its answer."""
    async with pair(tmp_path) as relay:
        before = await names(relay)
        assert {"bad.ok", "good.ok"} <= before
        stuck = asyncio.create_task(relay.call(f"bad.{fault}", {}, {}, "c"))
        async with asyncio.timeout(30):
            while fault not in (tmp_path / "bad-FAULTY_JOURNAL").read_text():
                await asyncio.sleep(0.01)
        started = time.monotonic()
        listing = asyncio.create_task(names(relay))
        assert await slowest_call(relay) < reg.LISTING_SECONDS / 2
        assert not listing.done()  # those calls were made while the listing waited
        assert await listing == before
        assert time.monotonic() - started < 2 * reg.LISTING_SECONDS
        assert "bad: no answer yet; its last checked tools are shown, not refreshed" in caplog.text
        # The same listing is still under way, so nobody waits for it again.
        started = time.monotonic()
        for _ in range(5):
            assert await names(relay) == before
        assert time.monotonic() - started < reg.LISTING_SECONDS / 2
        assert not stuck.done()
        (tmp_path / "bad-FAULTY_RESUME").touch()
        assert not (await stuck).is_error
        assert not (await relay.call("bad.ok", {}, {}, "c")).is_error


@pytest.mark.e2e
@pytest.mark.slow
async def test_a_server_that_hangs_at_start_delays_only_a_listing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    frozen = tmp_path / "bad-FAULTY_FROZEN"
    frozen.touch()
    started = time.monotonic()
    async with pair(tmp_path) as relay:
        assert time.monotonic() - started < 1  # its handshake may take 60 s
        # A call before any listing asks its own server only.
        assert not (await relay.call("good.ok", {}, {}, "c")).is_error
        shown = await names(relay)
        assert "good.ok" in shown
        assert not any(name.startswith("bad.") for name in shown)
        assert "bad: no answer yet; it shows no tools" in caplog.text
        frozen.unlink()
        assert not (await relay.call("bad.ok", {}, {}, "c")).is_error
        assert await names(relay) > shown


async def test_a_call_is_unknown_only_when_no_server_can_have_it() -> None:
    down = Moody("a")
    down.turn("down")
    relay = RelayServer(UpstreamRegistry([down, Moody("b")]), [])

    async def code(name: str) -> str:
        return str((await relay.call(name, {}, {}, "c")).content[0]["text"]).partition(":")[0]

    assert await code("a.x") == errors.UPSTREAM_ERROR
    for name in ("x", "z.x", "b.nope", ".x", ""):
        assert await code(name) == errors.UNKNOWN_TOOL
    assert await code("b.x") == "b x"


async def test_a_list_the_transform_refuses_is_not_shown() -> None:
    registry = UpstreamRegistry([Moody("a"), Moody("b")])

    def keep(server_id: str, tools: object) -> list[ToolDef]:
        return [ToolDef("x", "", {})]

    def refuse(server_id: str, tools: object) -> list[ToolDef]:
        if server_id == "a":
            raise UpstreamError("a", "listing refused")
        return keep(server_id, tools)

    assert [e.name for e in await registry.refresh(keep)] == ["a.x", "b.x"]
    assert [e.name for e in await registry.refresh(refuse)] == ["b.x"]
    assert [e.name for e in await registry.refresh(keep)] == ["a.x", "b.x"]
