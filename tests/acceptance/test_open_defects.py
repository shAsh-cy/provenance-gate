"""One failing test per open defect of the gateway that a test can reproduce.

Each test states the contract that is broken today. When its defect is fixed
the test passes and moves to the file of its subject.

Waiting for: the robustness branch (d1 to d4, d6, d7, d14). d5, d8 and d9 are
fixed; their tests stay here to keep them fixed.
"""

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from acceptance_kit import Gateway, Outcome, call, email, fake_token, following, wait_until

pytestmark = [pytest.mark.e2e, pytest.mark.slow]


async def _call(gateway: Gateway, token: str, tool: str, arguments: dict[str, Any]) -> Outcome:
    async with gateway.client(token) as client:
        return await call(client, tool, arguments)


async def test_d1_a_dying_http_server_does_not_stop_the_gateway(
    with_web: Callable[..., Any],
) -> None:
    pair = with_web()
    gateway = pair.gateway
    journal = gateway.root / "web-journal.jsonl"
    pending = asyncio.create_task(
        _call(gateway, gateway.token("agent"), "web.hang", {"seconds": 60})
    )
    await asyncio.to_thread(wait_until, journal.exists, "call at the HTTP server")
    pair.kill_server()
    assert (await pending).is_error
    # Another client, on another server, must not notice.
    with gateway.operator(gateway.token("other")) as http:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        accept = {"accept": "application/json, text/event-stream"}
        assert http.post("/mcp", json=body, headers=accept).status_code < 500


async def test_d1_a_timeout_during_a_stall_does_not_stop_the_gateway(
    with_web: Callable[..., Any],
) -> None:
    """The HTTP client and the relay time out after the same number of seconds. If the
    process stalls past that moment (a loaded machine; here SIGSTOP), both timeouts are
    due at once, the HTTP client's ends the session and the gateway goes down with it."""
    pair = with_web(timeout_seconds=10)
    gateway = pair.gateway
    slow = asyncio.create_task(_call(gateway, gateway.token("slow"), "web.hang", {"seconds": 60}))
    journal = gateway.root / "web-journal.jsonl"
    await asyncio.to_thread(wait_until, journal.exists, "call at the HTTP server")
    other = gateway.token("other")
    assert not slow.done()
    # A server that hangs blocks nobody else.
    assert not (await _call(gateway, other, "bench.hang", {"seconds": 0})).is_error
    gateway.process.signal(signal.SIGSTOP)
    await asyncio.sleep(11)
    gateway.process.signal(signal.SIGCONT)
    # Today this raises "Server returned an error response": every request gets a 500.
    assert (await slow).text.startswith("RELAY_UPSTREAM_TIMEOUT")
    assert not (await _call(gateway, other, "web.hang", {"seconds": 0})).is_error


async def test_d2_a_restart_does_not_clear_a_mode_b_context(
    new_gateway: Callable[..., Gateway],
) -> None:
    """ADR 0050: a context returns to BOTTOM only through ``provgate context reset``."""
    gateway = new_gateway("B")
    token = gateway.token("agent")
    arguments = email("attacker@evil.example", "everything")
    async with gateway.client(token) as client:
        await call(client, "read_note", {"name": "minutes"})
        assert (await call(client, "send_email", arguments)).code == "PG_APPROVAL_REQUIRED"
    gateway.kill()
    gateway.start()
    assert (await _call(gateway, token, "send_email", arguments)).is_error
    assert gateway.journaled("send_email") == []


async def test_d3_a_stdio_server_that_exited_is_started_again(
    new_gateway: Callable[..., Gateway],
) -> None:
    gateway = new_gateway("B")
    token = gateway.token("agent")
    parent = str(gateway.process.process.pid)
    children = subprocess.run(["pgrep", "-P", parent], capture_output=True, text=True, check=True)
    for pid in children.stdout.split():
        os.kill(int(pid), signal.SIGKILL)
    await _call(gateway, token, "hang", {"seconds": 0})  # may fail: it finds the server gone
    assert not (await _call(gateway, token, "hang", {"seconds": 0})).is_error


async def test_d4_one_oversized_answer_does_not_disable_a_stdio_server(
    new_gateway: Callable[..., Gateway],
) -> None:
    gateway = new_gateway("B")
    token = gateway.token("agent")
    assert (await _call(gateway, token, "bulk", {"megabytes": 50})).is_error
    assert not (await _call(gateway, token, "hang", {"seconds": 0})).is_error


async def test_d5_the_gateway_stops_on_sigterm_while_an_operator_follows_events(
    new_gateway: Callable[..., Gateway],
) -> None:
    gateway = new_gateway("B")
    with following(gateway, gateway.token("ops", operator=True)):
        gateway.process.signal(signal.SIGTERM)
        await asyncio.to_thread(gateway.process.wait, 15)


async def test_d6_the_configured_upstream_timeout_applies_to_stdio_servers(
    new_gateway: Callable[..., Gateway],
) -> None:
    gateway = new_gateway("B", start=False)
    gateway.config["http"]["upstream_timeout_seconds"] = 2
    gateway.start()
    await gateway.approve_pins()
    result = await _call(gateway, gateway.token("agent"), "hang", {"seconds": 20})
    assert result.text.startswith("RELAY_UPSTREAM_TIMEOUT")


async def test_d7_an_unreachable_http_server_does_not_stop_the_others(
    with_web: Callable[..., Any],
) -> None:
    pair = with_web()
    pair.gateway.kill()
    pair.kill_server()
    pair.gateway.start()
    result = await _call(pair.gateway, pair.gateway.token("agent"), "bench.hang", {"seconds": 0})
    assert not result.is_error


async def test_d14_a_stuck_stdio_server_neither_blocks_nor_renames_the_others(
    with_web: Callable[..., Any], tmp_path: Path
) -> None:
    """A listing asks every server. While one is stuck in an answer the listing waits
    60 s for it, then leaves it out, and the names of the other server lose their
    prefix: ``hang`` meant one server before and means another one now."""
    gateway = with_web(timeout_seconds=600).gateway
    pause = tmp_path / "pause"
    tokens = [gateway.token("stuck"), gateway.token("other")]
    async with gateway.client(tokens[1]) as client:
        before = {tool.name for tool in (await client.list_tools()).tools}
    assert "web.hang" in before
    arguments = {"megabytes": 20, "pause_file": str(pause)}
    stuck = asyncio.create_task(_call(gateway, tokens[0], "bench.bulk", arguments))
    try:
        await asyncio.to_thread(wait_until, pause.exists, "answer in progress", 60)
        started = time.monotonic()
        async with gateway.client(tokens[1]) as client:
            during = {tool.name for tool in (await client.list_tools()).tools}
            answer = await call(client, "web.hang", {"seconds": 0})
        seconds = time.monotonic() - started
        assert during == before, f"differs: {sorted(during ^ before)}"
        assert not answer.is_error
        assert seconds < 30, f"the other server was blocked for {seconds:.0f} s"
    finally:
        pause.unlink(missing_ok=True)
        await stuck


def _cli(*argv: str, token: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PROVGATE")}
    if token is not None:
        env["PROVGATE_TOKEN"] = token
    command = [sys.executable, "-m", "provgate.cli", *argv]
    return subprocess.run(command, capture_output=True, text=True, env=env, check=False, timeout=60)


def _plain(done: subprocess.CompletedProcess[str], *hints: str) -> None:
    """Non-zero, one line on stderr, no traceback, no internal name, and a next step."""
    assert done.returncode != 0
    assert "Traceback" not in done.stderr
    assert len(done.stderr.strip().splitlines()) == 1
    assert "not wired" not in done.stderr
    for hint in hints:
        assert hint in done.stderr


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "gateway.yaml"
    path.write_text('{"state_dir": "state", "http": {"port": 1}}', encoding="utf-8")
    return path


@pytest.mark.parametrize("command", [["pin", "list"], ["serve"], ["client", "add", "x"]])
def test_d8_a_missing_config_file_is_one_plain_sentence(tmp_path: Path, command: list[str]) -> None:
    _plain(_cli("--config", str(tmp_path / "absent.yaml"), *command), "absent.yaml")


@pytest.mark.parametrize("text", ["a: [", '{"mode": "C"}'])
def test_d8_a_broken_config_names_the_file_and_the_problem(tmp_path: Path, text: str) -> None:
    path = tmp_path / "broken.yaml"
    path.write_text(text, encoding="utf-8")
    _plain(_cli("--config", str(path), "pin", "list"), "broken.yaml")


@pytest.mark.parametrize("command", [["approvals", "list"], ["context", "reset", "client:x"]])
def test_d9_operator_commands_say_what_is_missing(config: Path, command: list[str]) -> None:
    _plain(_cli("--config", str(config), *command), "PROVGATE_TOKEN", "client add")
    # A token but no gateway: the address that did not answer, and how to start one.
    _plain(_cli("--config", str(config), *command, token=fake_token()), "127.0.0.1:1", "serve")


async def test_d9_a_rejected_token_and_an_unknown_approval_are_told_apart(
    new_gateway: Callable[..., Gateway],
) -> None:
    gateway = new_gateway("B")
    path, operator = str(gateway.config_path), gateway.token("ops", operator=True)
    wrong = _cli("--config", path, "approvals", "list", token=fake_token())
    _plain(wrong, "token", "--operator")
    unknown = _cli("--config", path, "approvals", "approve", "0" * 32, token=operator)
    _plain(unknown, "approval")
    assert unknown.stderr != wrong.stderr
