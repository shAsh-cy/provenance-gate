"""``provgate serve`` stops on SIGTERM and Ctrl-C while a client reads ``/events``."""

from __future__ import annotations

import json
import re
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.e2e

REPO = Path(__file__).resolve().parents[3]
STOP_SECONDS = 10


class Served:
    """A real ``provgate serve`` process, over HTTP or stdio, and an operator token for it."""

    def __init__(self, directory: Path, mode: str) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port: int = probe.getsockname()[1]
        config = directory / "gateway.yaml"
        policy = {"cedar_dir": str(REPO / "policies")}
        config.write_text(
            json.dumps({"state_dir": "state", "policy": policy, "http": {"port": self.port}})
        )
        self.command = [sys.executable, "-m", "provgate.cli", "--config", str(config)]
        added = self.run("client", "add", "watcher", "--operator")
        found = re.search(r"^token: (\S+)$", added.stdout, re.M)
        assert found is not None
        self.token = found.group(1)
        http = ["--http", f"127.0.0.1:{self.port}"] if mode == "http" else []
        self.process = subprocess.Popen(
            [*self.command, "serve", *http],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*self.command, *args], capture_output=True, text=True, timeout=60, check=False
        )

    def wait_until_up(self) -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and self.process.poll() is None:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                return
            except OSError:
                time.sleep(0.1)
        pytest.fail("the gateway did not start")


@pytest.fixture(params=["http", "stdio"])
def served(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Served]:
    gateway = Served(tmp_path, request.param)
    try:
        gateway.wait_until_up()
        yield gateway
    finally:
        gateway.process.kill()
        gateway.process.communicate(timeout=30)


@pytest.mark.parametrize("stop", ["SIGTERM", "SIGINT"])
def test_a_signal_ends_the_stream_and_the_process(served: Served, stop: str) -> None:
    headers = {"Authorization": f"Bearer {served.token}"}
    url = f"http://127.0.0.1:{served.port}/events"
    with httpx.stream("GET", url, headers=headers, timeout=60) as response:
        lines = response.iter_lines()
        assert '"type":"hello"' in next(lines)
        served.process.send_signal(getattr(signal, stop))
        served.process.wait(STOP_SECONDS)
        assert list(lines) == [""], "the stream ends without an error"
    assert served.process.stderr is not None
    assert "Traceback" not in served.process.stderr.read()
    assert served.run("audit", "verify").returncode == 0


def test_a_stdio_client_that_leaves_ends_the_process(tmp_path: Path) -> None:
    gateway = Served(tmp_path, "stdio")
    try:
        gateway.wait_until_up()
        headers = {"Authorization": f"Bearer {gateway.token}"}
        url = f"http://127.0.0.1:{gateway.port}/events"
        with httpx.stream("GET", url, headers=headers, timeout=60) as response:
            lines = response.iter_lines()
            next(lines)
            assert gateway.process.stdin is not None
            gateway.process.stdin.close()
            assert gateway.process.wait(STOP_SECONDS) == 0
    finally:
        gateway.process.kill()
        gateway.process.wait(30)
