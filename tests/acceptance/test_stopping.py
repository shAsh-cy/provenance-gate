"""Stopping the gateway: what the audit log and a waiting client are left with.

The upstream server keeps its own journal, so the tests compare what it
received with what the gateway recorded, call by call: every call in a test has
arguments of its own, and its decision is found by the call hash. The write
interval of the audit log is set to a minute: a process that ends without
closing its log loses the records of that minute for certain, not once in a
while.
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
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest
from acceptance_kit import Gateway, Json, call, wait_until
from mcp_relay.types import ToolCall
from provgate import wire
from provgate.gateway.labeljson import parse_label
from provgate.gateway.modes import mcp_reserved
from provgate.gateway.wiring import call_hasher
from provgate.ports import ArgLabel

pytestmark = pytest.mark.e2e

SLOW_WRITER = {"fsync_interval_ms": 60_000}
STOP_SECONDS = 20
FORCED = 128 + signal.SIGINT
LOG_FAILED = 1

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


def heeds_ctrl_c(argv: list[str]) -> list[str]:
    """``argv`` with SIGINT as a terminal gives it. A program started in the background,
    as pytest may be, ignores SIGINT, and so does every program it starts."""
    reset = "import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL)"
    return [sys.executable, "-c", f"{reset}; os.execv(sys.argv[1], sys.argv[1:])", *argv]


@contextmanager
def on_stdio(gateway: Gateway) -> Iterator[StdioSession]:
    argv = [sys.executable, "-m", "provgate.cli", "--config", str(gateway.config_path), "serve"]
    env = {k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ}
    with (gateway.root / "stdio.log").open("ab") as log:
        process = subprocess.Popen(
            heeds_ctrl_c(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, env=env
        )
    try:
        yield StdioSession(process)
    finally:
        process.kill()
        process.communicate(timeout=30)


def _hashes_as(decision: Json, line: Json) -> set[str]:
    """The hash of a call from the journal, had it been decided as ``decision`` was:
    with the ``_meta`` the server received, and without the protocol's own keys, which
    the gateway's client adds when the caller sent none."""
    labels = tuple(ArgLabel(p, parse_label(v)) for p, v in decision["arg_labels"].items())
    context, tool = decision["context_id"], line["tool"]
    control = parse_label(decision["control_label"])
    own = {k: v for k, v in line["meta"].items() if not mcp_reserved(k)}
    return {
        call_hasher(
            ToolCall(decision["server"], tool, line["arguments"], context, "", meta),
            labels,
            control,
        )
        for meta in (line["meta"], own)
    }


def assert_every_call_is_audited(gateway: Gateway) -> None:
    received = gateway.journaled()
    assert received
    texts = Counter(json.dumps(line, sort_keys=True) for line in received)
    assert max(texts.values()) == 1, "give every call arguments of its own"
    allowed = [
        record["body"]
        for record in gateway.audit()
        if record["kind"] == "decision" and record["body"]["allowed"]
    ]
    recorded = {body["call_hash"] for body in allowed}
    assert len(recorded) == len(allowed)
    lost = [
        line
        for line in received
        if not any(_hashes_as(b, line) & recorded for b in allowed if b["tool"] == line["tool"])
    ]
    assert not lost, "no decision in the log for these calls"
    assert gateway.audit_ok()


class Scripted:
    """A gateway whose journal and log are what a test says."""

    def __init__(self, received: list[str], recorded: list[str]) -> None:
        self._received = received
        self._recorded = recorded

    def journaled(self) -> list[Json]:
        return [self._line(name) for name in self._received]

    def _line(self, name: str) -> Json:
        return {"tool": "read_note", "arguments": {"name": name}, "meta": {}}

    def audit(self) -> list[Json]:
        label = {"integrity": "trusted_user", "confidentiality": "user", "readers": ["alice"]}
        body: Json = {"tool": "read_note", "server": "bench", "context_id": "c", "allowed": True}
        body |= {"control_label": label, "arg_labels": {"$['name']": label}}
        hashes = [h for name in self._recorded for h in _hashes_as(body, self._line(name))]
        return [{"kind": "decision", "body": {**body, "call_hash": h}} for h in hashes]

    def audit_ok(self) -> bool:
        return True


def test_a_lost_decision_is_found_when_the_counts_agree() -> None:
    assert_every_call_is_audited(Scripted(["a", "b", "c"], ["a", "b", "c", "never sent"]))  # type: ignore[arg-type]
    with pytest.raises(AssertionError, match="no decision in the log"):
        assert_every_call_is_audited(Scripted(["a", "b", "c"], ["a", "b", "never sent"]))  # type: ignore[arg-type]


@pytest.mark.parametrize("port_taken", [False, True], ids=["operator-api", "port-taken"])
@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_on_stdio_loses_no_record(
    stop: signal.Signals, port_taken: bool, new_gateway: NewGateway
) -> None:
    """With the port taken the operator server is not there to see the signal."""
    gateway = new_gateway(audit=SLOW_WRITER)
    if not port_taken:
        gateway.kill()
    with on_stdio(gateway) as session:
        for i in range(20):
            session.call("read_note", name=f"n{i}")
        wait_until(lambda: len(gateway.journaled("read_note")) == 20, "20 calls")
        session.call("hang", seconds=60)
        wait_until(lambda: gateway.journaled("hang"), "a call in progress")
        session.process.send_signal(stop)
        assert session.process.wait(STOP_SECONDS) == -stop
    assert_every_call_is_audited(gateway)


async def _calls_then(gateway: Gateway, act: Callable[[], None]) -> None:
    async with gateway.client(gateway.token("agent")) as client:
        for i in range(5):
            await call(client, "read_note", {"name": f"n{i}"})
    act()


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_on_http_loses_no_record(stop: signal.Signals, new_gateway: NewGateway) -> None:
    gateway = new_gateway(audit=SLOW_WRITER)
    asyncio.run(_calls_then(gateway, lambda: gateway.process.signal(stop)))
    assert gateway.process.wait(STOP_SECONDS) == (-stop if stop == signal.SIGTERM else 0)
    assert_every_call_is_audited(gateway)


def test_a_call_cut_off_says_that_its_outcome_is_unknown(new_gateway: NewGateway) -> None:
    gateway = new_gateway(audit=SLOW_WRITER)

    async def cut_off() -> str:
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
        return outcome.decision_id

    decision_id = asyncio.run(cut_off())
    assert gateway.process.wait(STOP_SECONDS) == -signal.SIGTERM
    assert "Traceback" not in gateway.process.output()
    assert_every_call_is_audited(gateway)
    outcomes = [r["body"] for r in gateway.audit() if r["kind"] == "outcome"]
    assert [(o["decision_id"], o["code"]) for o in outcomes] == [
        (decision_id, "PG_OUTCOME_UNKNOWN")
    ]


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


# ---- a log that cannot be written -------------------------------------------------------


def assert_loss_is_reported(printed: str) -> None:
    errors = [line for line in printed.splitlines() if line.startswith("error: ")]
    assert errors
    assert "audit log" in errors[0]
    assert "`provgate audit verify` cannot see" in errors[0]
    assert " Next: " in errors[0]
    assert "Traceback" not in printed


@contextmanager
def unwritable_log(gateway: Gateway) -> Iterator[None]:
    """The head of the log cannot be replaced, so closing the log fails."""
    gateway.audit_dir.chmod(0o500)
    try:
        yield
    finally:
        gateway.audit_dir.chmod(0o700)


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT, None], ids=str)
def test_on_stdio_a_log_that_cannot_be_written_is_an_error(
    stop: signal.Signals | None, new_gateway: NewGateway
) -> None:
    gateway = new_gateway(audit=SLOW_WRITER)
    gateway.kill()
    with on_stdio(gateway) as session:
        session.call("read_note", name="n")
        wait_until(lambda: gateway.journaled("read_note"), "the call")
        with unwritable_log(gateway):
            if stop is None:
                assert session.process.stdin is not None
                session.process.stdin.close()
            else:
                session.process.send_signal(stop)
            assert session.process.wait(STOP_SECONDS) == LOG_FAILED
        session.process.stdin = None
    assert_loss_is_reported((gateway.root / "stdio.log").read_text(encoding="utf-8"))


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_on_http_a_log_that_cannot_be_written_is_an_error(
    stop: signal.Signals, new_gateway: NewGateway
) -> None:
    gateway = new_gateway(audit=SLOW_WRITER)
    with unwritable_log(gateway):
        asyncio.run(_calls_then(gateway, lambda: gateway.process.signal(stop)))
        assert gateway.process.wait(STOP_SECONDS) == LOG_FAILED
    assert_loss_is_reported(gateway.process.output())


# ---- a signal before the gateway is up ----------------------------------------------------


def test_ctrl_c_while_the_program_loads_prints_no_traceback(new_gateway: NewGateway) -> None:
    gateway = new_gateway(start=False)
    gateway.config_path.write_text(json.dumps(gateway.config), encoding="utf-8")
    argv = [sys.executable, "-X", "importtime", "-m", "provgate.cli"]
    argv += ["--config", str(gateway.config_path), "serve"]
    log = gateway.root / "imports.log"
    with log.open("wb") as err:
        process = subprocess.Popen(heeds_ctrl_c(argv), stdin=subprocess.PIPE, stderr=err)
    try:
        wait_until(lambda: "pydantic_core" in log.read_text(encoding="utf-8"), "the imports", 60)
        process.send_signal(signal.SIGINT)
        assert process.wait(STOP_SECONDS) == -signal.SIGINT
    finally:
        process.kill()
        process.communicate(timeout=30)
    printed = log.read_text(encoding="utf-8")
    assert "Traceback" not in printed
    assert "KeyboardInterrupt" not in printed


def _children(process: int) -> list[str]:
    tasks = Path(f"/proc/{process}/task").glob("*/children")
    return [child for task in tasks for child in task.read_text().split()]


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_one_signal_ends_the_wait_for_a_server_that_never_answers(
    stop: signal.Signals, new_gateway: NewGateway
) -> None:
    gateway = new_gateway(start=False)
    silent = {"command": "/bin/sleep", "args": ["300"]}
    gateway.config["servers"][0]["transport"] |= silent
    gateway.start()  # the port opens whether or not the servers are connected
    process = gateway.process.process
    children = wait_until(lambda: _children(process.pid), "the server")
    gateway.process.signal(stop)
    assert gateway.process.wait(STOP_SECONDS) == (-stop if stop == signal.SIGTERM else 0)
    assert "Traceback" not in gateway.process.output()
    assert not [pid for pid in children if Path(f"/proc/{pid}").exists()]
    assert gateway.audit_ok()
