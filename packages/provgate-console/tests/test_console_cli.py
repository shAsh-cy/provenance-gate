"""The command line: errors in one sentence, and the real process end to end."""

import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from provgate_console import cli
from provgate_console.cli import main, parse_gateway, parse_host, parse_port
from provgate_console.errors import ConsoleError
from provgate_console.link import GatewayAddress, fixes_for
from provgate_console.server import bind

ROOT = Path(__file__).parents[3]


@pytest.fixture(autouse=True)
def _no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROVGATE_TOKEN", raising=False)


@pytest.mark.parametrize(
    ("arguments", "sentence"),
    [
        ([], "command line"),
        (["start"], "command line"),
        (["serve", "--unknown"], "command line"),
        (["serve", "--port"], "command line"),
        (["serve", "--gateway", "127.0.0.1:8787"], "not a URL"),
        (["serve", "--gateway", "http://127.0.0.1"], "not a URL"),
        (["serve", "--gateway", "https://127.0.0.1:1"], "not a URL"),
        (["serve", "--gateway", "http://a:b@127.0.0.1:1"], "not a URL"),
        (["serve", "--gateway", "http://127.0.0.1:1/x"], "not a URL"),
        (["serve", "--gateway", "http://127.0.0.1:99999"], "not a URL"),
        (["serve", "--gateway", "http://[bad:1"], "not a URL"),
        (["serve", "--gateway", "http://192.0.2.1:8787"], "on this machine"),
        (["serve", "--gateway", "http://127.0.0.1.evil.example:1"], "on this machine"),
        (["serve", "--host", "0.0.0.0"], "loopback"),
        (["serve", "--host", "::"], "loopback"),
        (["serve", "--host", ""], "loopback"),
        (["serve", "--host", "example.com"], "loopback"),
        (["serve", "--port", "http"], "port number"),
        (["serve", "--port", "65536"], "port number"),
        (["serve", "--port", "000000999999"], "port number"),
        (["serve", "--port", "-1"], "port number"),
        (["serve", "--token-file", "/nonexistent/token"], "--token-file"),
    ],
)
def test_errors_are_one_sentence_and_a_next_step(arguments, sentence, capsys) -> None:
    assert main(arguments) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert sentence in err
    assert len(err.strip().splitlines()) == 1
    assert "Traceback" not in err


def test_a_token_pasted_as_an_argument_is_not_repeated(token, capsys) -> None:
    for arguments in (
        ["serve", "--token", token],
        [token],
        ["serve", token],
        ["serve", "--token-file", token],
        ["serve", "--gateway", token],
        ["serve", "--host", token],
        ["serve", "--port", token],
        ["serve", f"--{token}"],
    ):
        assert main(arguments) == 2
        out, err = capsys.readouterr()
        assert token not in out + err


def test_a_malformed_token_in_the_environment(monkeypatch, capsys) -> None:
    monkeypatch.setenv("PROVGATE_TOKEN", "not a token")
    assert main(["serve", "--port", "0"]) == 2
    err = capsys.readouterr().err
    assert "client add" in err
    assert "not a token" not in err


def test_port_in_use(capsys) -> None:
    with bind("127.0.0.1", 0) as sock:
        assert main(["serve", "--port", str(sock.getsockname()[1])]) == 2
    assert "already in use" in capsys.readouterr().err


def test_accepted_values() -> None:
    assert parse_gateway("http://localhost:8787/").url == "http://localhost:8787"
    assert parse_gateway("http://[::1]:8787").netloc == "[::1]:8787"
    assert (parse_host("localhost"), parse_host("::1")) == ("127.0.0.1", "::1")
    assert (parse_port("0"), parse_port("65535")) == (0, 65535)
    with pytest.raises(ConsoleError):
        parse_host("fe80::1%lo")


def test_serve_prints_the_link_once_it_listens(monkeypatch, capsys, tmp_path) -> None:
    async def announce_only(self, sockets) -> None:
        self._announce()
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.ConsoleServer, "serve", announce_only)
    assert main(["serve", "--port", "0", "--web-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert re.search(r"  http://127\.0\.0\.1:\d+/login\?code=[\w-]{43}\n", out)
    assert "Build it with: cd web && npm ci && npm run build" in out


# ---- the real process ---------------------------------------------------------------


@pytest.fixture
def gateway_config(tmp_path: Path) -> Path:
    (tmp_path / "state").mkdir(mode=0o700)
    config = tmp_path / "gateway.yaml"
    config.write_text(
        f"version: 1\nmode: B\nstate_dir: {tmp_path / 'state'}\nservers: []\n"
        f"policy:\n  cedar_dir: {ROOT / 'policies'}\n",
        encoding="utf-8",
    )
    return config


def _start(arguments: list[str], env: dict[str, str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from provgate_console.cli import main; raise SystemExit(main())",
            *arguments,
        ],
        env={**os.environ, **env},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _login_link(process: subprocess.Popen[str]) -> str:
    assert process.stdout is not None
    for line in process.stdout:
        if "/login?code=" in line:
            return line.strip()
    raise AssertionError("no login link")


@pytest.mark.e2e
@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGTERM])
def test_process_keeps_the_token_to_itself_and_exits_promptly(how, token, site_dir) -> None:
    process = _start(
        ["serve", "--port", "0", "--gateway", "http://127.0.0.1:1", "--web-dir", str(site_dir)],
        {"PROVGATE_TOKEN": token},
    )
    try:
        link = _login_link(process)
        base, _, _ = link.partition("/login")
        assert token not in Path(f"/proc/{process.pid}/cmdline").read_text()
        with httpx.Client(base_url=base, trust_env=False) as client:
            client.get(link)
            deadline = time.monotonic() + 20
            while client.get("/api/session").json()["gateway"]["state"] != "unreachable":
                assert time.monotonic() < deadline
                time.sleep(0.1)
            with client.stream("GET", "/api/events") as tab:
                assert tab.status_code == 200
                started = time.monotonic()
                process.send_signal(how)
                out, err = process.communicate(timeout=20)
        assert time.monotonic() - started < 15
    finally:
        process.kill()
        process.wait()
    assert process.returncode in (0, -how)
    assert "Traceback" not in err
    assert "uv run provgate serve --http 127.0.0.1:1" in err
    for secret in (token, link.partition("code=")[2]):
        assert secret not in out + err


@pytest.mark.e2e
def test_the_shown_commands_work_as_they_are(gateway_config, site_dir) -> None:
    """Paste ``start_gateway`` and ``new_token`` into a shell: the console connects."""
    with bind("127.0.0.1", 0) as one, bind("127.0.0.1", 0) as two:
        gateway = GatewayAddress("127.0.0.1", one.getsockname()[1])
        port = two.getsockname()[1]
    fixes = fixes_for(gateway, port)
    env = {**os.environ, "PROVGATE_CONFIG": str(gateway_config), "UV_FROZEN": "1"}
    shells = [
        subprocess.Popen(
            ["bash", "-c", command],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
        for command in (fixes.start_gateway, fixes.new_token)
    ]
    try:
        link = _login_link(shells[1])
        with httpx.Client(trust_env=False) as client:
            client.get(link)
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                state = client.get(f"http://127.0.0.1:{port}/api/session").json()["gateway"]
                if state["state"] == "connected":
                    break
                time.sleep(0.2)
            assert state["state"] == "connected"
            listed = client.get(f"http://127.0.0.1:{port}/api/approvals")
            assert listed.json() == {"approvals": []}
    finally:
        # The console goes before the gateway, which waits for open streams to end.
        for shell in reversed(shells):
            os.killpg(shell.pid, signal.SIGTERM)
            shell.communicate(timeout=30)
