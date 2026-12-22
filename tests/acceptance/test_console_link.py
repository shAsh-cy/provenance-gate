"""The console's one link to the gateway: failures, restarts, tabs and shutdown (ADR 0078)."""

import signal
from collections.abc import Callable, Iterator

import pytest
from acceptance_kit import STOP_SIGNALS, Gateway, Stream, call, fake_token, wait_until
from console_kit import (
    Console,
    CountingProxy,
    StubGateway,
    Tab,
    decision_event,
    error_of,
    silent_reader,
)

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

FLOOD, FILLER = 20_000, 2_000


@pytest.fixture
def stub() -> Iterator[Callable[..., StubGateway]]:
    made: list[StubGateway] = []

    def build(schema_version: int = 1) -> StubGateway:
        made.append(StubGateway(schema_version))
        return made[-1]

    try:
        yield build
    finally:
        for gateway in made:
            gateway.close()


async def _seen(gateway: Gateway, token: str, *streams: Stream) -> None:
    """One more call by an agent shows up in every given tab."""
    async with gateway.client(token) as client:
        outcome = await call(client, "hang", {"seconds": 0})
    for stream in streams:
        stream.find("decision", decision_id=outcome.decision_id)


def _link(stream: Stream, state: str) -> None:
    """A ``link`` event with this state arrived; a tab learns of a change without asking."""

    def arrived() -> bool:
        return any(state in {e.get("state"), e.get("gateway", {}).get("state")} for e in links())

    def links() -> list[dict]:
        return [e for e in list(stream.events) if e.get("type") == "link" or "state" in e]

    wait_until(arrived, f"link event with state {state}", 60)


async def test_a_gateway_that_is_down_at_start(
    new_gateway: Callable[..., Gateway], new_console: Callable[..., Console]
) -> None:
    gateway = new_gateway("B")
    agent, operator = gateway.token("agent"), gateway.token("ops", operator=True)
    gateway.kill()
    tab = new_console(gateway.base, operator).log_in()
    link = tab.await_link("unreachable")
    assert link["url"].rstrip("/") == gateway.base
    assert "provgate serve" in link["fix"]
    assert tab.http.get("/data/evidence.json").status_code == 200
    assert error_of(tab.resolve("0" * 32)) == "gateway_unavailable"
    assert error_of(tab.http.get("/api/approvals")) == "gateway_unavailable"
    stream = tab.events()
    assert stream.status == 200

    gateway.start()
    _link(stream, "connected")
    assert tab.await_link("connected")["mode"] == "B"
    await _seen(gateway, agent, stream)


async def test_a_gateway_restart_in_the_middle_of_a_stream(
    new_gateway: Callable[..., Gateway], new_console: Callable[..., Console]
) -> None:
    gateway = new_gateway("B")
    agent, operator = gateway.token("agent"), gateway.token("ops", operator=True)
    tab = new_console(gateway.base, operator).log_in()
    tab.await_link("connected")
    stream = tab.events()
    await _seen(gateway, agent, stream)

    gateway.kill()
    _link(stream, "unreachable")
    before = len(stream.events)
    gateway.start()
    wait_until(lambda: "connected" in str(stream.events[before:]), "link event after the restart")
    await _seen(gateway, agent, stream)
    assert not stream.ended, "the tab had to open its stream again"


@pytest.mark.parametrize(
    ("token", "state"),
    [(fake_token(), "token_rejected"), (None, "token_missing")],
    ids=["rejected", "missing"],
)
def test_a_bad_or_missing_token(
    gateway_b: Gateway, new_console: Callable[..., Console], token: str | None, state: str
) -> None:
    console = new_console(gateway_b.base, token)
    tab = console.log_in()
    link = tab.await_link(state)
    assert "client add" in link["fix"]
    assert "--operator" in link["fix"]
    assert tab.http.get("/data/evidence.json").status_code == 200
    if token is not None:
        assert token not in console.service.output()


def test_a_client_token_is_not_an_operator_token(
    gateway_b: Gateway, new_console: Callable[..., Console]
) -> None:
    link = (
        new_console(gateway_b.base, gateway_b.token("plain")).log_in().await_link("token_rejected")
    )
    assert "--operator" in link["fix"]


def test_a_gateway_with_another_event_schema(
    stub: Callable[..., StubGateway], new_console: Callable[..., Console]
) -> None:
    tab = new_console(stub(schema_version=2).base, fake_token()).log_in()
    link = tab.await_link("version_mismatch")
    assert link["gateway_version"] == "9.9.9"


def test_a_tab_that_never_reads_costs_neither_memory_nor_the_other_tab(
    stub: Callable[..., StubGateway], new_console: Callable[..., Console]
) -> None:
    gateway = stub()
    console = new_console(gateway.base, fake_token())
    tab = console.log_in()
    tab.await_link("connected")
    fast = tab.events()
    with silent_reader(tab):
        gateway.send(decision_event(1, "before"))
        fast.find("decision", tool="before")
        before = console.rss_kb()
        filler = "x" * FILLER
        for start in range(0, FLOOD, 500):
            gateway.send(*(decision_event(start + i + 2, "flood", filler) for i in range(500)))
        gateway.send(decision_event(FLOOD + 2, "after"))
        # A bounded buffer may drop from the flood, but never the newest event.
        fast.find("decision", seconds=90, tool="after")
        assert tab.link_state() == "connected"
        assert console.rss_kb() - before < FLOOD * FILLER / 1024 / 2


async def test_two_tabs_share_one_gateway_stream(
    gateway_b: Gateway, new_console: Callable[..., Console]
) -> None:
    proxy = CountingProxy(gateway_b.port)
    try:
        operator, agent = gateway_b.token("tabs-ops", operator=True), gateway_b.token("tabs")
        tab = new_console(proxy.base, operator).log_in()
        tab.await_link("connected")
        one, two = tab.events(), tab.events()
        await _seen(gateway_b, agent, one, two)
        tab.streams[0].close()
        three = tab.events()
        await _seen(gateway_b, agent, two, three)
        assert proxy.streams == 1
    finally:
        proxy.close()


def test_the_number_of_tabs_is_bounded(
    gateway_b: Gateway, new_console: Callable[..., Console]
) -> None:
    tab = new_console(gateway_b.base, gateway_b.token("many-ops", operator=True)).log_in()
    for _ in range(100):
        if tab.events().status != 200:
            break
    else:
        pytest.fail("100 event streams were accepted")
    assert error_of(tab.http.get("/api/events")) == "too_many_tabs"
    assert tab.session()


@pytest.mark.parametrize("number", STOP_SIGNALS, ids=lambda s: signal.Signals(s).name)
def test_it_stops_promptly_with_open_streams(
    gateway_b: Gateway, new_console: Callable[..., Console], number: int
) -> None:
    operator = gateway_b.token(f"stop-ops-{number}", operator=True)
    console = new_console(gateway_b.base, operator)
    tab = console.log_in()
    tab.await_link("connected")
    streams = [tab.events(), tab.events()]
    console.service.signal(number)
    console.service.wait(10)
    wait_until(lambda: all(stream.ended for stream in streams), "end of the tabs' streams")


def test_the_gateway_stops_promptly_while_a_console_is_connected(
    new_gateway: Callable[..., Gateway], new_console: Callable[..., Console]
) -> None:
    gateway = new_gateway("B")
    tab = new_console(gateway.base, gateway.token("ops", operator=True)).log_in()
    tab.await_link("connected")
    stream = tab.events()
    gateway.process.signal(signal.SIGTERM)
    gateway.process.wait(10)
    _link(stream, "unreachable")


async def test_a_console_killed_during_a_stream_leaves_the_gateway_alone(
    gateway_b: Gateway, new_console: Callable[..., Console]
) -> None:
    operator, agent = gateway_b.token("kill-ops", operator=True), gateway_b.token("kill")
    console = new_console(gateway_b.base, operator)
    tab: Tab = console.log_in()
    await _seen(gateway_b, agent, tab.events())
    console.service.kill()
    await _seen(gateway_b, agent)
    again = new_console(gateway_b.base, operator).log_in()
    again.await_link("connected")
    await _seen(gateway_b, agent, again.events())
