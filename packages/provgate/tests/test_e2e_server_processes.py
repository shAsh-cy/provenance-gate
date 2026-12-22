"""No server process outlives the gateway, whatever ends it: one that ignores the end of
its input, one that ignores SIGTERM too, and what a server started."""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from mcp_relay.testservers.sandbox_paths import interpreter_paths

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

REPO = Path(__file__).resolve().parents[3]
STOP_SECONDS = 15
"""5 s for calls in progress and 4 s for the servers, on a busy machine."""


def running(marker: str) -> list[int]:
    found = []
    for entry in Path("/proc").iterdir():
        try:
            line = (entry / "cmdline").read_bytes().split(b"\0")
            state = (entry / "stat").read_text().rpartition(")")[2].split()[0]
        except (OSError, IndexError):
            continue
        if marker.encode() in line and state != "Z":
            found.append(int(entry.name))
    return found


def until(condition: Callable[[], object], what: str, seconds: float = 40.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(0.05)


class Gateway:
    def __init__(self, root: Path, over: str, args: list[str], mode: str) -> None:
        self.root = root
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        sandbox: dict[str, object] = {"mode": mode}
        if mode == "required":
            sandbox["read_only"] = list(interpreter_paths())
        transport = {
            "kind": "stdio",
            "command": args[0],
            "args": args[1:],
            "sandbox": sandbox,
        }
        config = {
            "state_dir": "state",
            "policy": {"cedar_dir": str(REPO / "policies")},
            "http": {"port": port},
            "servers": [{"id": "s", "transport": transport}],
        }
        path = root / "gateway.yaml"
        path.write_text(json.dumps(config))
        http = ["--http", f"127.0.0.1:{port}"] if over == "http" else []
        self.process = subprocess.Popen(
            [sys.executable, "-m", "provgate.cli", "--config", str(path), "serve", *http],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def servers(self) -> list[int]:
        return [pid for pid in running(str(self.root / "server")) if pid != self.process.pid]


def launch(root: Path, over: str, stubborn: bool, mode: str = "off") -> Gateway:
    """The server names a path under ``root`` in its arguments, as does its child."""
    marker = str(root / "server")
    child = ["import time,signal", "signal.signal(15, signal.SIG_IGN)"] if stubborn else []
    code = ";".join([*(child or ["import time"]), "time.sleep(3600)"])
    parent = (
        f"import subprocess,sys;subprocess.Popen([sys.executable,'-c',{code!r},sys.argv[1]]);{code}"
    )
    return Gateway(root, over, [sys.executable, "-c", parent, marker], mode)


@pytest.fixture
def cleaned(tmp_path: Path) -> Iterator[Path]:
    try:
        yield tmp_path
    finally:
        for pid in running(str(tmp_path / "server")):
            os.kill(pid, signal.SIGKILL)


@pytest.mark.parametrize("over", ["stdio", "http"])
@pytest.mark.parametrize("stubborn", [False, True])
@pytest.mark.parametrize("ending", ["SIGTERM", "SIGINT", "twice"])
def test_a_signal_ends_every_server_process(
    cleaned: Path, over: str, stubborn: bool, ending: str
) -> None:
    gateway = launch(cleaned, over, stubborn)
    try:
        until(lambda: len(gateway.servers()) >= 2, "the server and its child to run")
        started = time.monotonic()
        name = "SIGINT" if ending == "twice" else ending
        gateway.process.send_signal(getattr(signal, name))
        if ending == "twice":
            time.sleep(0.3)
            gateway.process.send_signal(signal.SIGINT)
        gateway.process.wait(STOP_SECONDS)
        assert gateway.servers() == []
        assert time.monotonic() - started < STOP_SECONDS
    finally:
        gateway.process.kill()
        gateway.process.wait(30)


def test_a_client_that_leaves_ends_every_server_process(cleaned: Path) -> None:
    gateway = launch(cleaned, "stdio", stubborn=True)
    try:
        until(lambda: len(gateway.servers()) >= 2, "the server and its child to run")
        assert gateway.process.stdin is not None
        gateway.process.stdin.close()
        gateway.process.wait(STOP_SECONDS)
        assert gateway.servers() == []
    finally:
        gateway.process.kill()
        gateway.process.wait(30)


@pytest.mark.parametrize(("mode", "left"), [("off", 1), ("required", 0)])
def test_a_killed_gateway_takes_its_server_with_it(cleaned: Path, mode: str, left: int) -> None:
    """The kernel ends the server itself. What the server started ends too in a PID
    namespace, and is documented to remain without one."""
    gateway = launch(cleaned, "http", stubborn=True, mode=mode)
    try:
        until(lambda: len(gateway.servers()) >= 2, "the server and its child to run")
        gateway.process.kill()
        gateway.process.wait(30)
        until(lambda: len(gateway.servers()) <= left, "the server to end", 10)
    finally:
        gateway.process.kill()
        gateway.process.wait(30)
