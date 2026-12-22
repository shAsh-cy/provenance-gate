"""Two windows of one client: two stdio gateways on one state directory (ADR 0082)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from provgate.cli import main
from provgate.gateway.wiring import build_services

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

REPO = Path(__file__).resolve().parents[3]
CALLS = 40


def configured(root: Path) -> Path:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    transport = {
        "kind": "stdio",
        "command": sys.executable,
        "args": ["-m", "mcp_relay.testservers.noop"],
        "sandbox": {"mode": "off"},
    }
    config = {
        "state_dir": "state",
        "policy": {"cedar_dir": str(REPO / "policies")},
        "http": {"port": port},
        "servers": [
            {"id": "s", "transport": transport, "tools": {"noop": {"consequential": False}}}
        ],
    }
    path = root / "gateway.yaml"
    path.write_text(json.dumps(config))
    return path


def gateway(config: Path) -> Client:
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "provgate.cli", "--config", str(config), "serve"],
        env={k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ},
    )
    return Client(stdio_client(server), cache=None)


async def approve(config: Path) -> None:
    pins = build_services(config).pins
    async with asyncio.timeout(90), gateway(config) as client:
        while pins.diff("s").manifest_sha256 is None:  # a listing waits 3 s for the server
            await client.list_tools()
            await asyncio.sleep(0.05)
    pins.approve("s", pins.diff("s").manifest_sha256 or "")


async def window(config: Path, calls: int, others: asyncio.Barrier) -> list[str]:
    """One client with a gateway of its own. Returns the context of every answer."""
    async with gateway(config) as client:
        await client.list_tools()
        await others.wait()
        results = await asyncio.gather(*(client.call_tool("noop", {}) for _ in range(calls)))
        assert [str(r.content) for r in results if r.is_error] == []
        await others.wait()
    return [str(v) for r in results for k, v in (r.meta or {}).items() if k.endswith("/context")]


async def test_the_log_of_two_windows_verifies_with_every_decision_of_both(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = configured(tmp_path)
    await approve(config)

    together = asyncio.Barrier(3)
    async with asyncio.TaskGroup() as tasks:
        windows = [tasks.create_task(window(config, CALLS, together)) for _ in range(2)]
        await together.wait()
        for _ in range(3):  # reading while both write
            verify = [sys.executable, "-m", "provgate.cli", "--config", str(config), "audit"]
            shown = await asyncio.to_thread(
                subprocess.run, [*verify, "verify"], capture_output=True, text=True, check=False
            )
            assert shown.returncode == 0, shown.stdout + shown.stderr
        await together.wait()
    contexts = [task.result() for task in windows]
    assert len(set(contexts[0] + contexts[1])) == 2

    assert main(["--config", str(config), "audit", "verify"]) == 0
    capsys.readouterr()
    assert main(["--config", str(config), "audit", "tail", "-n", "1000"]) == 0
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    decisions = [r for r in records if r["kind"] == "decision"]
    answered = Counter(contexts[0] + contexts[1])
    assert Counter(r["body"]["context_id"] for r in decisions) == answered
    assert set(answered.values()) == {CALLS}
    writers = {r["body"]["context_id"]: r["writer"] for r in decisions}
    assert len(set(writers.values())) == 2
    assert all(r["writer"] == writers[r["body"]["context_id"]] for r in decisions)


class Session:
    """A client on a gateway process of its own, which the test can kill."""

    def __init__(self, config: Path) -> None:
        self.log = config.with_name("stdio.log")
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "provgate.cli", "--config", str(config), "serve"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log,
            )
        client = {"name": "test", "version": "1"}
        self.request("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo=client)
        self.send({"method": "notifications/initialized"})
        self.request("tools/list")

    def send(self, message: dict[str, object]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        self.process.stdin.flush()

    def request(self, method: str, **params: object) -> dict[str, Any]:
        assert self.process.stdout is not None
        self.send({"id": method, "method": method, "params": params})
        for line in self.process.stdout:
            answer = json.loads(line)
            if answer.get("id") == method:
                return dict(answer["result"])
        raise AssertionError(f"the gateway ended: {self.log.read_text()}")

    def refused(self, tool: str) -> bool:
        return bool(self.request("tools/call", name=tool, arguments={}).get("isError"))

    def end(self) -> None:
        self.process.communicate(timeout=60)

    def kill(self) -> None:
        self.process.kill()
        self.process.communicate(timeout=60)


async def test_what_a_session_reads_after_a_reset_waits_for_its_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operator resets a live session, which reads again and is killed. A session that
    came and went meanwhile must not clear that."""
    config = configured(tmp_path)
    body = json.loads(config.read_text())
    act = {**body["servers"][0], "id": "act", "tools": {"noop": {"consequential": True}}}
    config.write_text(json.dumps({**body, "servers": [*body["servers"], act]}))
    pins = build_services(config).pins
    async with asyncio.timeout(90), gateway(config) as client:
        while None in (pins.diff("s").manifest_sha256, pins.diff("act").manifest_sha256):
            await client.list_tools()
            await asyncio.sleep(0.05)
    for server in ("s", "act"):
        pins.approve(server, pins.diff(server).manifest_sha256 or "")
    monkeypatch.setenv("PROVGATE_TOKEN", build_services(config).clients.add("op", "operator"))

    sessions: list[Session] = []

    def start() -> Session:
        sessions.append(Session(config))
        return sessions[-1]

    try:
        lost = start()
        assert not lost.refused("s.noop")  # what it returns counts as untrusted
        lost.kill()
        live = start()
        assert live.refused("act.noop")
        found = re.search(r"context reset (stdio:\w+)", live.log.read_text())
        assert found is not None
        assert main(["--config", str(config), "context", "reset", found[1]]) == 0
        assert not live.refused("act.noop")
        assert not live.refused("s.noop")
        other = start()
        other.refused("act.noop")
        other.end()
        live.kill()
        assert start().refused("act.noop")
    finally:
        for session in sessions:
            session.kill()
