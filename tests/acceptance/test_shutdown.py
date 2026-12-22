"""The audit log is complete whichever way a busy gateway ends.

Every call of the flood carries its own number twice: in an argument, which
the upstream server journals, and as the only reader of that argument's label,
which the decision record keeps. So a call the server received can be matched
to its own decision, and a missing one is not hidden by a decision for a call
that was never delivered.

The flood is sent without waiting for answers. The test ends the gateway once
the server has received ``ENOUGH`` calls, in the middle of the rest.
"""

import asyncio
import contextlib
import json
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from acceptance_kit import (
    Gateway,
    Outcome,
    audit_verify,
    call,
    decided_calls,
    numbered_call,
    received_calls,
    wait_until,
)
from mcp import Client

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

FLOOD, ENOUGH = 3000, 60
ENDINGS = ("SIGINT", "SIGTERM", "client-exit")


async def _call(client: Client, number: int) -> Outcome:
    params = numbered_call(number)
    return await call(client, params["name"], params["arguments"], params["_meta"])


def _assert_complete(gateway: Gateway) -> None:
    """Every call the server received has its decision, and the log verifies."""
    received = received_calls(gateway)
    assert len(received) >= ENOUGH
    missing = received - decided_calls(gateway)
    assert not missing, f"{len(missing)} of {len(received)} received calls have no decision"
    done = audit_verify(gateway)
    assert done.returncode == 0, done.stdout + done.stderr


def _busy(gateway: Gateway) -> None:
    wait_until(lambda: len(gateway.journaled("read_note")) >= ENOUGH, "calls at the server", 90)


@pytest.mark.parametrize("ending", ENDINGS)
async def test_http_mode_records_every_forwarded_call(
    new_gateway: Callable[..., Gateway], ending: str
) -> None:
    gateway = new_gateway("A")
    token = gateway.token("agent")

    async def flood() -> None:
        async with gateway.client(token) as client:
            calls = (_call(client, n) for n in range(FLOOD))
            await asyncio.gather(*calls)

    sending = asyncio.create_task(flood())
    try:
        await asyncio.to_thread(_busy, gateway)
        assert not sending.done(), "the flood ended before the gateway did"
        if ending == "client-exit":
            sending.cancel()
            with contextlib.suppress(asyncio.CancelledError, BaseExceptionGroup):
                await sending
            # The gateway goes on without that client and is then stopped at rest.
            async with gateway.client(token) as client:
                assert not (await _call(client, FLOOD)).is_error
            gateway.process.signal(signal.SIGTERM)
        else:
            gateway.process.signal(getattr(signal, ending))
        await asyncio.to_thread(gateway.process.wait, 30)
    finally:
        sending.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception, BaseExceptionGroup):
            await sending
    _assert_complete(gateway)


@pytest.fixture
def stdio_gateway(
    new_gateway: Callable[..., Gateway], tmp_path: Path
) -> Iterator[tuple[Gateway, subprocess.Popen[bytes]]]:
    """``provgate serve`` as a client starts it, on pipes, with its pins approved before."""
    gateway = new_gateway("A")
    gateway.kill()
    argv = [sys.executable, "-m", "provgate.cli", "--config", str(gateway.config_path), "serve"]
    with (tmp_path / "stdio.log").open("wb") as log:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
    try:
        yield gateway, process
    finally:
        process.kill()
        process.wait(20)
        for pipe in (process.stdin, process.stdout):
            with contextlib.suppress(OSError):
                assert pipe is not None
                pipe.close()


def _send(process: subprocess.Popen[bytes], message: dict[str, Any]) -> None:
    assert process.stdin is not None
    process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
    process.stdin.flush()


def _answer(process: subprocess.Popen[bytes], number: str) -> dict[str, Any]:
    assert process.stdout is not None
    for line in process.stdout:
        message = json.loads(line)
        if message.get("id") == number:
            assert "result" in message, message
            return dict(message["result"])
    raise AssertionError("the gateway closed its output")


@pytest.mark.parametrize("ending", ENDINGS)
def test_stdio_mode_records_every_forwarded_call(
    stdio_gateway: tuple[Gateway, subprocess.Popen[bytes]], ending: str
) -> None:
    gateway, process = stdio_gateway
    hello = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "flood", "version": "1"},
    }
    _send(process, {"id": "hello", "method": "initialize", "params": hello})
    _answer(process, "hello")
    _send(process, {"method": "notifications/initialized"})
    _send(process, {"id": "list", "method": "tools/list", "params": {}})
    assert _answer(process, "list")["tools"]
    for number in range(400):  # fits the pipes, so nothing here waits for the gateway
        _send(process, {"id": number, "method": "tools/call", "params": numbered_call(number)})
    _busy(gateway)
    if ending == "client-exit":
        assert process.stdin is not None
        assert process.stdout is not None
        process.stdout.close()
        process.stdin.close()
    else:
        process.send_signal(getattr(signal, ending))
    process.wait(30)
    _assert_complete(gateway)
