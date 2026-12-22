"""A failing upstream costs its own calls only, and a later call reaches it again."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress

import httpx2
import pytest
import uvicorn
from mcp_relay import errors
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.server import RelayServer
from mcp_relay.testservers.faulty_http import FaultyServer
from mcp_relay.transports import HttpUpstream, _client, _limits
from mcp_relay.types import ToolDef, ToolResult

pytestmark = pytest.mark.slow

LIMIT = 1024 * 1024


@asynccontextmanager
async def relayed(*servers: FaultyServer, timeout: float = 20.0) -> AsyncIterator[RelayServer]:
    ids = [f"s{i}" for i in range(len(servers))]
    upstreams = [
        HttpUpstream(server_id, server.url, timeout_seconds=timeout)
        for server_id, server in zip(ids, servers, strict=True)
    ]
    for server in servers:
        await server.start()
    try:
        async with RelayServer(UpstreamRegistry(upstreams), []).running() as relay:
            await relay.list_tools()
            yield relay
    finally:
        for server in servers:
            await server.stop()


async def call(relay: RelayServer, name: str) -> ToolResult:
    return await relay.call(name, {}, {}, "c")


def code(result: ToolResult) -> str:
    assert result.is_error
    text = result.content[0]["text"]
    assert isinstance(text, str)
    found = text.partition(":")[0]
    assert text == f"{found}: {errors.client_message(found)}"  # nothing of the upstream's
    return found


FAILED = errors.UPSTREAM_ERROR
FAULTS = {
    "reset": FAILED,
    "garbage": FAILED,
    "not_json": FAILED,
    "deep_json": FAILED,
    "html": FAILED,
    "status": FAILED,
    "half": FAILED,
    "half_sse": FAILED,
    "gzip": FAILED,
    "accepted": FAILED,
    "redirect": FAILED,
    "huge": FAILED,
    "huge_sse": FAILED,
}


@pytest.mark.parametrize("modern", [True, False])
@pytest.mark.parametrize("fault", FAULTS)
async def test_one_bad_answer_ends_one_call(
    new_port: Callable[[], int],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: str,
    modern: bool,
) -> None:
    monkeypatch.setattr("mcp_relay.transports.http.MAX_ANSWER_BYTES", LIMIT)
    server = FaultyServer(new_port(), modern=modern, huge_bytes=64 * LIMIT)
    async with relayed(server) as relay:
        slow = asyncio.create_task(call(relay, "hang"))
        await server.started.wait()
        assert code(await call(relay, fault)) == FAULTS[fault]
        assert ("over the size limit" in caplog.text) is fault.startswith("huge")
        assert not slow.done()  # a call in progress on the same server goes on
        assert not (await call(relay, "ok")).is_error
        slow.cancel()
        with pytest.raises(asyncio.CancelledError):
            await slow
        assert not (await call(relay, "ok")).is_error
    assert server.calls == ["hang", fault, "ok", "ok"]
    assert (server.handshakes == 0) is modern
    # The limit is enforced while reading: the server could not send the rest.
    assert server.sent < 32 * LIMIT


async def test_repeated_resets_neither_delay_nor_end_other_calls(
    new_port: Callable[[], int],
) -> None:
    server = FaultyServer(new_port(), modern=True)
    async with relayed(server) as relay:
        slow = asyncio.create_task(call(relay, "hang"))
        await server.started.wait()
        for _ in range(6):
            assert code(await call(relay, "reset")) == FAILED
            assert not (await call(relay, "ok")).is_error
        assert not slow.done()
        slow.cancel()


@pytest.mark.parametrize("modern", [True, False])
async def test_two_servers_die_together_and_come_back(
    new_port: Callable[[], int], modern: bool
) -> None:
    dying = [FaultyServer(new_port(), modern=modern) for _ in range(2)]
    steady = FaultyServer(new_port(), modern=modern)
    async with relayed(*dying, steady) as relay:
        pending = [asyncio.create_task(call(relay, f"s{i}.hang")) for i in range(2)]
        for server in dying:
            await server.started.wait()
        await asyncio.gather(*(server.stop() for server in dying))
        assert [code(result) for result in await asyncio.gather(*pending)] == [FAILED] * 2
        assert code(await call(relay, "s0.ok")) == FAILED
        assert not (await call(relay, "s2.ok")).is_error
        for server in dying:
            await server.start()
        for i in range(2):
            await until_ok(relay, f"s{i}.ok")
    assert [server.calls for server in dying] == [["hang", "ok"]] * 2


async def until_ok(relay: RelayServer, name: str) -> None:
    """The backoff may refuse calls for up to its bound."""
    async with asyncio.timeout(30):
        while (await call(relay, name)).is_error:
            await asyncio.sleep(0.05)


async def test_connections_with_calls_to_end_are_bounded(new_port: Callable[[], int]) -> None:
    server = FaultyServer(new_port(), modern=True)
    async with relayed(server) as relay:
        slow = []
        for _ in range(2 * _client.MAX_CONNECTIONS):
            slow.append(asyncio.create_task(call(relay, "hang")))
            while server.calls.count("hang") < len(slow):
                await asyncio.sleep(0.005)
            await call(relay, "reset")
        upstream = relay._registry.get("s0")
        assert len(upstream._owned) <= _client.MAX_CONNECTIONS + 1
        assert not slow[-1].done()
        assert code(await slow[0]) == FAILED
        for task in slow:
            task.cancel()


@pytest.mark.parametrize("modern", [True, False])
@pytest.mark.parametrize("fault", ["hang", "stall_body", "wrong_id"])
async def test_no_answer_is_a_timeout(
    new_port: Callable[[], int], monkeypatch: pytest.MonkeyPatch, fault: str, modern: bool
) -> None:
    server = FaultyServer(new_port(), modern=modern)
    async with relayed(server) as relay:
        # Only the faulty call gets the short timeout: a busy machine may need more than
        # that for a good one, and a connection left broken still fails after 20 s.
        with monkeypatch.context() as short:
            short.setattr(relay._registry.get("s0"), "_timeout", 1.0)
            assert code(await call(relay, fault)) == errors.UPSTREAM_TIMEOUT
        assert not (await call(relay, "ok")).is_error
    assert server.calls == [fault, "ok"]


@pytest.mark.parametrize("fault", ["hang", "stall_body"])
async def test_the_http_clients_own_timeout_ends_one_call(
    new_port: Callable[[], int], monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    """Whichever timeout is served before the other after a stall, the outcome is the same."""
    monkeypatch.setattr("mcp_relay.transports.http.READ_MARGIN_SECONDS", -9.0)
    server = FaultyServer(new_port(), modern=True)
    async with relayed(server, timeout=10.0) as relay:
        assert code(await call(relay, fault)) == errors.UPSTREAM_TIMEOUT
        assert not (await call(relay, "ok")).is_error


@pytest.mark.parametrize("modern", [True, False])
async def test_a_client_that_disconnects_mid_call_harms_nobody(
    new_port: Callable[[], int], modern: bool
) -> None:
    server, port = FaultyServer(new_port(), modern=modern), new_port()
    await server.start()
    registry = UpstreamRegistry([HttpUpstream("s", server.url, timeout_seconds=20)])
    app = RelayServer(registry, []).http_app()
    downstream = uvicorn.Server(uvicorn.Config(app, port=port, log_level="error", lifespan="on"))
    serving = asyncio.create_task(downstream.serve())
    try:
        async with asyncio.timeout(30):
            while not downstream.started:
                await asyncio.sleep(0.01)
        async with httpx2.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=20) as http:
            assert (await post(http, "ok")).status_code == 200
            for _ in range(3):
                server.started.clear()
                leaving = asyncio.create_task(post(http, "hang"))
                await server.started.wait()
                leaving.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await leaving
                assert "fine" in (await post(http, "ok")).text
        assert registry.get("s").epoch == 1  # still the same connection
    finally:
        downstream.should_exit = True
        downstream.force_exit = True
        await serving
        await server.stop()


async def post(http: httpx2.AsyncClient, tool: str) -> httpx2.Response:
    params = {"name": tool, "arguments": {}}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    accept = {"accept": "application/json, text/event-stream"}
    return await http.post("/mcp", json=body, headers=accept)


async def test_a_server_that_was_down_at_start_keeps_its_names_and_connects_later(
    new_port: Callable[[], int],
) -> None:
    down, up = FaultyServer(new_port(), modern=True), FaultyServer(new_port(), modern=True)
    down.tools = up.tools = ["ok"]
    listing = await _tools_of(up)
    registry = UpstreamRegistry(
        [HttpUpstream(i, s.url, timeout_seconds=5) for i, s in (("down", down), ("up", up))],
        expected=lambda server_id: listing,
    )
    await up.start()
    try:
        async with RelayServer(registry, []).running() as relay:
            # Its approved tools, as nobody has listed it since the start.
            assert [tool.name for tool in await relay.list_tools()] == ["down.ok", "up.ok"]
            assert code(await call(relay, "down.ok")) == FAILED
            assert not (await call(relay, "up.ok")).is_error
            await down.start()
            await until_ok(relay, "down.ok")
            assert [t.name for t in await relay.list_tools()] == ["down.ok", "up.ok"]
    finally:
        await up.stop()
        await down.stop()


async def _tools_of(server: FaultyServer) -> list[ToolDef]:
    await server.start()
    try:
        async with HttpUpstream("x", server.url, timeout_seconds=5) as upstream:
            return list(await upstream.list_tools())
    finally:
        await server.stop()


@pytest.mark.parametrize("modern", [True, False])
async def test_an_answer_that_never_ends_is_closed_after_its_call(
    new_port: Callable[[], int], monkeypatch: pytest.MonkeyPatch, modern: bool
) -> None:
    """Every byte is in time for the read timeout, so only the whole answer can be late."""
    monkeypatch.setattr("mcp_relay.transports.http.READ_MARGIN_SECONDS", -18.0)
    server = FaultyServer(new_port(), modern=modern)
    async with relayed(server) as relay:
        assert code(await call(relay, "drip")) == errors.UPSTREAM_TIMEOUT
        async with asyncio.timeout(10):
            await server.hung_up.wait()
        assert not (await call(relay, "ok")).is_error


async def test_no_call_precedes_the_check_of_a_new_connection(
    new_port: Callable[[], int],
) -> None:
    """A connection made by anyone else (here a bare fetch) carries no call until its
    tools have passed the interceptors."""
    server = FaultyServer(new_port(), modern=True)
    async with relayed(server) as relay:
        registry = relay._registry
        await server.stop()
        assert code(await call(relay, "ok")) == FAILED
        await server.start()
        async with asyncio.timeout(30):
            while registry.get("s0").epoch is None:
                with suppress(errors.UpstreamError):
                    await registry.fetch("s0")
                await asyncio.sleep(0.05)
        with pytest.raises(errors.UpstreamError):
            registry.checked("s0")
        assert not (await call(relay, "ok")).is_error
        registry.checked("s0")


def test_every_refusal_has_its_own_exception() -> None:
    assert _limits._BY_CODE[_limits.TOO_LARGE.code] is errors.AnswerTooLargeError
