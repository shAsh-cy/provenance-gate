"""The commands the web page's Live view suggests, run as written against a real gateway.

The page renders ``commands.json``; this test reads that same file, runs each
command in a shell-free subprocess and opens ``/events`` with the token printed.
"""

from __future__ import annotations

import json
import os
import re
import shlex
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
LIVE = REPO / "web" / "src" / "views" / "live"
COMMANDS: dict[str, str] = json.loads((LIVE / "commands.json").read_text(encoding="utf-8"))
PAGE_PORT = "8787"
"""The port in the page's serve command; the page itself swaps it for the one entered."""
PAGE_ORIGIN = "http://localhost:4317"
REMOVE_TOKEN = "provgate client remove live-view"
"""What the refusal of a taken name tells the operator to run; no page shows it."""


SOURCES = {
    path.relative_to(REPO / "web" / "src").as_posix(): path.read_text(encoding="utf-8")
    for path in sorted((REPO / "web" / "src").rglob("*.ts*"))
    if ".test." not in path.name and path.suffix in {".ts", ".tsx"}
}
"""The pages and what they are built from, without their tests."""
IMPORT = re.compile(r'^import COMMANDS from "[./\w]*/commands\.json";$', re.M)
WRITTEN_OUT = re.compile(
    r"provgate(?:-console)? (?:-|(?:serve|client|approvals|pin|context|audit|doctor)\b)"
)


def _used(source: str) -> set[str]:
    return set(re.findall(r"\bCOMMANDS\.(\w+)", source))


def test_the_pages_show_the_commands_of_the_file_and_no_other() -> None:
    # The console holds the token (ADR 0078), so Minimal asks for the console alone.
    assert _used(SOURCES["views/live/LiveView.tsx"]) == {"console"}
    assert _used(SOURCES["checkpoint/Live.tsx"]) == {"addToken", "serve", "console"}
    for name, source in SOURCES.items():
        assert not WRITTEN_OUT.search(source), f"{name} holds a command that no test runs"
        mentions = len(re.findall(r"\bCOMMANDS\b", source))
        known = len(IMPORT.findall(source)) + len(re.findall(r"\bCOMMANDS\.\w", source))
        assert mentions == known, f"{name} uses COMMANDS in a way this test cannot follow"
        assert not _used(source) or IMPORT.search(source), f"{name} has other COMMANDS"
        assert ('commands.json"' in source) == bool(IMPORT.search(source)), name
    used = set().union(*(_used(source) for source in SOURCES.values()))
    assert used == set(COMMANDS), "a key that no page shows, or a page with an unknown key"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """An operator's shell: ``provgate`` on PATH, the config named by its variable."""
    config = tmp_path / "gateway.yaml"
    policy = {"cedar_dir": str(REPO / "policies")}
    config.write_text(json.dumps({"state_dir": "state", "policy": policy}), encoding="utf-8")
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]])
    # serve reads no operator token: a wrong one in its environment changes nothing.
    return {**os.environ, "PATH": path, "PROVGATE_CONFIG": str(config), "PROVGATE_TOKEN": "wrong"}


def _run(command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        shlex.split(command), env=env, capture_output=True, text=True, timeout=60, check=False
    )


def _token(done: subprocess.CompletedProcess[str]) -> str:
    assert done.returncode == 0, done.stderr
    found = re.search(r"^token: (\S+)$", done.stdout, re.M)
    assert found is not None, done.stdout
    return found.group(1)


@pytest.fixture
def gateway(env: dict[str, str], tmp_path: Path) -> Iterator[str]:
    """The page's serve command on a free port; yields the gateway's base URL."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    assert PAGE_PORT in COMMANDS["serve"]
    command = shlex.split(COMMANDS["serve"].replace(PAGE_PORT, port))
    log = tmp_path / "serve.log"
    with log.open("wb") as output:
        process = subprocess.Popen(command, env=env, stdout=output, stderr=output)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and process.poll() is None:
            try:
                socket.create_connection(("127.0.0.1", int(port)), timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        assert process.poll() is None, log.read_text()
        yield f"http://127.0.0.1:{port}"
    finally:
        process.terminate()
        process.wait(30)


def _hello(base: str, token: str) -> tuple[int, dict[str, object] | None]:
    """What the page's request to ``/events`` gets: the status and the opening event."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "text/event-stream",
        "Origin": PAGE_ORIGIN,
    }
    with httpx.stream("GET", f"{base}/events", headers=headers, timeout=20) as response:
        if response.status_code != 200:
            return response.status_code, None
        line = next(line for line in response.iter_lines() if line.startswith("data: "))
        return 200, json.loads(line.removeprefix("data: "))


def test_the_suggested_token_command_opens_the_event_stream(
    gateway: str, env: dict[str, str]
) -> None:
    token = _token(_run(COMMANDS["addToken"], env))
    time.sleep(1.1)  # a running gateway reads new tokens at most once a second
    status, hello = _hello(gateway, token)
    assert status == 200
    assert hello is not None
    assert hello["type"] == "hello"


def test_the_approve_command_with_an_id_reaches_the_gateway(
    gateway: str, env: dict[str, str]
) -> None:
    """The page puts the id of the waiting call behind it. Here nothing waits."""
    operator = {**env, "PROVGATE_TOKEN": _token(_run(COMMANDS["addToken"], env))}
    address = gateway.removeprefix("http://")
    done = _run(f"{COMMANDS['approve']} {'0' * 32} --gateway {address}", operator)
    assert done.returncode == 1, done.stderr
    assert "the gateway holds no approval with this id" in done.stderr


def test_the_commands_of_the_rejected_screen_replace_a_refused_token(
    gateway: str, env: dict[str, str]
) -> None:
    client_scope = COMMANDS["addToken"].replace(" --operator", "")
    refused = _token(_run(client_scope, env))
    time.sleep(1.1)  # see above
    assert _hello(gateway, refused)[0] == 403
    taken = _run(COMMANDS["addToken"], env)
    assert taken.returncode == 1, "the name is taken until it is removed"
    assert REMOVE_TOKEN in taken.stdout + taken.stderr
    assert _run(REMOVE_TOKEN, env).returncode == 0
    renewed = _token(_run(COMMANDS["addToken"], env))
    time.sleep(1.1)  # a running gateway reads new tokens at most once a second
    assert _hello(gateway, renewed)[0] == 200
    assert _hello(gateway, refused)[0] == 401
