"""Stopping the gateway: what the audit log and a waiting client are left with.

The upstream server keeps its own journal, so the tests compare what it
received with what the gateway recorded. The write interval of the audit log is
set to a minute: a process that ends without closing its log loses the records
of that minute for certain, not once in a while.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress

import pytest
from acceptance_kit import Gateway, call, wait_until
from provgate import wire

pytestmark = pytest.mark.e2e

SLOW_WRITER = {"fsync_interval_ms": 60_000}
STOP_SECONDS = 20
FORCED = 128 + signal.SIGINT

type NewGateway = Callable[..., Gateway]


class StdioSession:
    """An MCP client of ``provgate serve`` on stdio that does not wait for answers."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.process = process
        self._next = 0
        self.ask("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo=CLIENT)
        self._read()
        self._send({"method": "notifications/initialized"})
        self.ask("tools/list")
        self._read()

    def _send(self, message: dict[str, object]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        self.process.stdin.flush()

    def _read(self) -> None:
        assert self.process.stdout is not None
        assert self.process.stdout.readline()

    def ask(self, method: str, **params: object) -> None:
        self._next += 1
        self._send({"id": self._next, "method": method, "params": params})

    def call(self, tool: str, **arguments: object) -> None:
        self.ask("tools/call", name=tool, arguments=arguments)


CLIENT = {"name": "stopping", "version": "1"}


@contextmanager
def on_stdio(gateway: Gateway) -> Iterator[StdioSession]:
    argv = [sys.executable, "-m", "provgate.cli", "--config", str(gateway.config_path), "serve"]
    env = {k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ}
    process = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env
    )
    try:
        yield StdioSession(process)
    finally:
        process.kill()
        process.communicate(timeout=30)


def assert_every_call_is_audited(gateway: Gateway, already: int = 0) -> None:
    received = gateway.journaled()
    decisions = [r for r in gateway.audit() if r["kind"] == "decision" and r["body"]["allowed"]]
    assert len(received) > already
    for tool in {line["tool"] for line in received}:
        recorded = [r for r in decisions if r["body"]["tool"] == tool]
        assert len(recorded) >= len(gateway.journaled(tool)), tool
    assert gateway.audit_ok()


@pytest.mark.parametrize("port_taken", [False, True], ids=["operator-api", "port-taken"])
@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_on_stdio_loses_no_record(
    stop: signal.Signals, port_taken: bool, new_gateway: NewGateway
) -> None:
    """With the port taken the operator server is not there to see the signal."""
    gateway = new_gateway(audit=SLOW_WRITER)
    if not port_taken:
        gateway.kill()
    before = len(gateway.journaled())
    with on_stdio(gateway) as session:
        for _ in range(20):
            session.call("read_note", name="n")
        wait_until(lambda: len(gateway.journaled("read_note")) == 20, "20 calls")
        session.call("hang", seconds=60)
        wait_until(lambda: gateway.journaled("hang"), "a call in progress")
        session.process.send_signal(stop)
        assert session.process.wait(STOP_SECONDS) == -stop
    assert_every_call_is_audited(gateway, before)


async def _calls_then(gateway: Gateway, act: Callable[[], None]) -> None:
    async with gateway.client(gateway.token("agent")) as client:
        for _ in range(5):
            await call(client, "read_note", {"name": "n"})
    act()


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_on_http_loses_no_record(stop: signal.Signals, new_gateway: NewGateway) -> None:
    gateway = new_gateway(audit=SLOW_WRITER)
    asyncio.run(_calls_then(gateway, lambda: gateway.process.signal(stop)))
    assert gateway.process.wait(STOP_SECONDS) == (-stop if stop == signal.SIGTERM else 0)
    assert_every_call_is_audited(gateway)


def test_a_call_cut_off_says_that_its_outcome_is_unknown(new_gateway: NewGateway) -> None:
    gateway = new_gateway(audit=SLOW_WRITER)

    async def cut_off() -> None:
        async with gateway.client(gateway.token("agent")) as client:
            waiting = asyncio.create_task(call(client, "hang", {"seconds": 60}))
            await asyncio.to_thread(wait_until, lambda: gateway.journaled("hang"), "the call")
            gateway.process.signal(signal.SIGTERM)
            outcome = await waiting
        assert outcome.is_error
        assert outcome.code == "PG_OUTCOME_UNKNOWN"
        assert outcome.text.startswith("PG_OUTCOME_UNKNOWN: ")
        assert outcome.decision_id
        assert outcome.meta[wire.CONTEXT_ID] == "client:agent"

    asyncio.run(cut_off())
    assert gateway.process.wait(STOP_SECONDS) == -signal.SIGTERM
    assert "Traceback" not in gateway.process.output()
    assert_every_call_is_audited(gateway)


def test_a_second_ctrl_c_ends_the_wait_and_loses_no_record(new_gateway: NewGateway) -> None:
    gateway = new_gateway(audit=SLOW_WRITER)
    token = gateway.token("agent")

    async def hang() -> None:
        async with gateway.client(token) as client:
            await call(client, "read_note", {"name": "n"})
            await call(client, "hang", {"seconds": 60})

    def client() -> None:
        with suppress(Exception):  # it loses its gateway
            asyncio.run(hang())

    waiting = threading.Thread(target=client)
    waiting.start()
    wait_until(lambda: gateway.journaled("hang"), "the call")
    gateway.process.signal(signal.SIGINT)
    wait_until(lambda: "Shutting down" in gateway.process.output(), "the wait")
    started = time.monotonic()
    gateway.process.signal(signal.SIGINT)
    assert gateway.process.wait(STOP_SECONDS) == FORCED
    assert time.monotonic() - started < 2.5, "a stopping gateway waits for 5 seconds"
    waiting.join(30)
    assert_every_call_is_audited(gateway)
