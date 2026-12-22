"""The command line: errors in one sentence, and the real process end to end."""

import asyncio
import contextlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import httpx
import pytest
from provgate_console import cli, terminal
from provgate_console.app import Listen
from provgate_console.cli import TerminalSide, main, parse_gateway, parse_port
from provgate_console.guard import WRONG_ADDRESS
from provgate_console.link import GatewayAddress, Launch, fixes_for
from provgate_console.login import LoginGate
from provgate_console.server import bind
from provgate_console.site import Site
from provgate_console.terminal import terminal_of

ROOT = Path(__file__).parents[3]


@pytest.fixture(autouse=True)
def _no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROVGATE_TOKEN", raising=False)
    monkeypatch.delenv("PROVGATE_CONFIG", raising=False)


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
        (["serve", "--host", "0.0.0.0"], "command line"),
        (["serve", "--plain-address", "--port", "4317"], "always random"),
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
    held = bind(0)
    assert main(["serve", "--port", str(held[0].getsockname()[1])]) == 2
    for sock in held:
        sock.close()
    assert "already in use" in capsys.readouterr().err


def test_accepted_values() -> None:
    assert parse_gateway("http://localhost:8787/").url == "http://localhost:8787"
    assert parse_gateway("http://[::1]:8787").netloc == "[::1]:8787"
    assert [parse_port(value, False) for value in (None, "0", "65535")] == [4317, 0, 65535]
    assert [parse_port(value, True) for value in (None, "0")] == [0, 0]


def test_serve_prints_the_link_once_it_listens(monkeypatch, capsys, tmp_path) -> None:
    async def announce_only(self, sockets) -> None:
        self._announce()
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.ConsoleServer, "serve", announce_only)
    monkeypatch.setattr(sys, "stdin", None)
    assert main(["serve", "--port", "0", "--web-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert re.search(r"  http://[a-z0-9]{20}\.localhost:\d+/login\?code=[\w-]{43}\n", out)
    assert "start again with --plain-address" in out
    assert cli.WEAKER not in out
    assert "Build it with: cd web && npm ci && npm run build" in out
    assert "needs a restart" in out
    assert main(["serve", "--plain-address", "--web-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert re.search(r"  http://127\.0\.0\.1:\d+/login\?code=[\w-]{43}\n", out)
    assert cli.WEAKER in out


def test_the_web_directory_must_not_hold_the_token(tmp_path, token, capsys, monkeypatch) -> None:
    monkeypatch.setattr(cli, "bind", mock.Mock(side_effect=AssertionError("it would serve")))
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("x")
    (tmp_path / "alias").symlink_to(tmp_path / "web")
    file = tmp_path / "web" / "token.json"
    file.write_text(token)
    file.chmod(0o600)
    for web, path in (
        (tmp_path / "web", file),
        (tmp_path, file),
        (tmp_path / "alias", file),
        (tmp_path / "web", tmp_path / "alias" / "token.json"),
    ):
        assert main(["serve", "--port", "0", "--web-dir", str(web), "--token-file", str(path)]) == 2
        assert "inside the --web-dir directory" in capsys.readouterr().err


def test_a_restart_repeats_every_option() -> None:
    options = ["--port", "0", "--web-dir", "w", "--token-file", "t"]
    args = cli.build_parser().parse_args(["serve", *options])
    gateway = parse_gateway(args.gateway)
    launch = cli.launch_of(args, gateway, 4400, {"PROVGATE_CONFIG": "x"})
    given = ("--gateway", gateway.url, "--port", "4400", "--web-dir", "w")
    assert launch.arguments == given
    assert (launch.token_file, launch.config_in_environment) == ("t", True)
    plain = cli.build_parser().parse_args(["serve"])
    launch = cli.launch_of(plain, gateway, 4317, {})
    assert launch.arguments == ("--gateway", gateway.url, "--port", "4317")
    weaker = cli.build_parser().parse_args(["serve", "--plain-address"])
    launched = cli.launch_of(weaker, gateway, 40000, {})
    assert launched.arguments == ("--gateway", gateway.url, "--plain-address")
    assert (launch.token_file, launch.config_in_environment) == (None, False)


async def _until(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


async def test_enter_in_the_terminal_gives_a_new_link(capsys, site_dir) -> None:
    master, slave = os.openpty()
    gate = LoginGate()
    side = TerminalSide(Listen.fresh(1), Site(site_dir), gate, slave)
    # A pseudo-terminal of a test is nobody's controlling terminal.
    with mock.patch.object(terminal.os, "tcgetpgrp", return_value=os.getpgrp()) as group:
        side.announce()
        out = capsys.readouterr().out
        assert "Press Enter here for a new link." in out
        older = re.findall(r"code=(\S+)", out)
        os.write(master, b"some text\n")
        links: list[str] = []
        await _until(
            lambda: links.extend(re.findall(r"code=(\S+)", capsys.readouterr().out)) or links
        )
        assert gate.redeem(older[0]) is None
        assert gate.redeem(links[0]) is not None
        # In the background it must not read: the system would stop the process.
        group.return_value = os.getpgrp() + 1
        with mock.patch.object(terminal, "_BACKGROUND_SECONDS", 0.05):
            os.write(master, b"\n")
            await asyncio.sleep(0.2)
            assert "code=" not in capsys.readouterr().out
            group.return_value = os.getpgrp()
            await _until(lambda: "code=" in capsys.readouterr().out)
        # Ctrl-D reads as an end of file, but the terminal is still there.
        os.write(master, b"\x04\x04")
        await asyncio.sleep(0.1)
        assert "code=" not in capsys.readouterr().out
        os.write(master, b"\n")
        await _until(lambda: "code=" in capsys.readouterr().out)
        # The terminal of another session, as under a supervisor: no job control.
        group.side_effect = OSError
        os.write(master, b"\n")
        await _until(lambda: "code=" in capsys.readouterr().out)
        os.close(master)
        await asyncio.sleep(0.1)  # the terminal goes away: no error, no busy loop
        assert not asyncio.get_running_loop().remove_reader(slave)
    side.close()
    os.close(slave)


def test_what_counts_as_a_terminal(tmp_path) -> None:
    master, slave = os.openpty()
    with os.fdopen(slave) as tty, (tmp_path / "f").open("w+") as file:
        assert terminal_of(tty) == slave
        assert terminal_of(file) is None
    assert terminal_of(None) is None
    assert terminal_of(tty) is None  # closed
    os.close(master)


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


@contextlib.contextmanager
def _signed_in(link: str) -> Iterator[httpx.Client]:
    """A client that opened the link. It connects to 127.0.0.1 by address and sends the
    console's name, because Python leaves names under ``localhost`` to the system."""
    host, _, path = link.removeprefix("http://").partition("/")
    base = f"http://127.0.0.1:{host.rsplit(':', 1)[1]}"
    with httpx.Client(base_url=base, headers={"host": host}, trust_env=False) as client:
        location = client.get(f"/{path}").headers["location"]
        client.headers["x-provgate-key"] = location.removeprefix("/#key=")
        yield client


@pytest.mark.e2e
@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGTERM])
def test_process_keeps_the_token_to_itself_and_exits_promptly(how, token, site_dir) -> None:
    process = _start(
        ["serve", "--port", "0", "--gateway", "http://127.0.0.1:1", "--web-dir", str(site_dir)],
        {"PROVGATE_TOKEN": token},
    )
    try:
        link = _login_link(process)
        assert token not in Path(f"/proc/{process.pid}/cmdline").read_text()
        with _signed_in(link) as client:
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
    assert "serve --http 127.0.0.1:1" in err
    for secret in (token, link.partition("code=")[2], client.headers["x-provgate-key"]):
        assert secret not in out + err


def _shell(command: str, env: dict[str, str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        ["bash", "-c", command],
        cwd=ROOT,
        env={**os.environ, "UV_FROZEN": "1", **env},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )


def _free_port() -> int:
    sockets = bind(0)
    port = sockets[0].getsockname()[1]
    for sock in sockets:
        sock.close()
    return port


@pytest.mark.e2e
@pytest.mark.parametrize("with_file", [False, True])
@pytest.mark.parametrize("in_environment", [False, True])
def test_the_shown_commands_work(
    gateway_config, site_dir, tmp_path, token, with_file, in_environment
) -> None:
    """Take both commands from a running console that has no usable token, fill in the
    config file if asked to, and paste them: the console connects, options kept."""
    config = {"PROVGATE_CONFIG": str(gateway_config)} if in_environment else {}
    gateway, port, file = f"http://127.0.0.1:{_free_port()}", _free_port(), tmp_path / "to ken"
    options = ["serve", "--gateway", gateway, "--port", str(port), "--web-dir", str(site_dir)]
    if with_file:
        file.write_text(token)
        file.chmod(0o600)
        options += ["--token-file", str(file)]

    def fill_in(command: str) -> str:
        assert ("GATEWAY_CONFIG" in command) != in_environment
        return command.replace("GATEWAY_CONFIG", shlex.quote(str(gateway_config)))

    console = _start(options, {"PROVGATE_TOKEN": token, **config})
    shells: list[subprocess.Popen[str]] = []
    try:
        before = _login_link(console)
        with _signed_in(before) as client:
            start = _wait_for(client, "unreachable")
            shells.append(_shell(fill_in(start["fix"]), config))
            fix = _wait_for(client, "token_rejected")["fix"]
            console.send_signal(signal.SIGTERM)
            console.communicate(timeout=30)
            shells.append(_shell(fill_in(fix), config))
            after = _login_link(shells[1])
            old = client.get("/api/session")  # a tab that was left open
            assert (old.status_code, old.text) == (403, WRONG_ADDRESS)
        assert f":{port}/" in after
        assert after.partition("/login")[0] != before.partition("/login")[0]
        with _signed_in(after) as client:
            _wait_for(client, "connected")
            listed = client.get("/api/approvals").json()
            assert (listed["approvals"], listed["dropped"]) == ([], 0)
            assert "<title>console</title>" in client.get("/").text  # the same --web-dir
            assert client.get("/data/bench.json").status_code == 200
    finally:
        console.kill()
        console.communicate()
        for shell in reversed(shells):
            os.killpg(shell.pid, signal.SIGTERM)
            shell.communicate(timeout=30)
    if with_file:
        assert token not in file.read_text()
        assert file.stat().st_mode & 0o777 == 0o600


def _wait_for(client: httpx.Client, state: str) -> dict:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        link = client.get("/api/session").json()["gateway"]
        if link["state"] == state:
            return link
        time.sleep(0.2)
    raise AssertionError(link)


@pytest.mark.e2e
@pytest.mark.parametrize("with_file", [False, True])
async def test_a_left_out_request_reaches_the_page_with_a_command(
    gateway, gateway_config, site_dir, tmp_path, token, with_file
) -> None:
    """The console process tells an open page; the command it shows asks the gateway."""
    file = tmp_path / "to ken"
    file.write_text(token)
    file.chmod(0o600)
    other = type(gateway)()
    await other.start()
    config = gateway_config.read_text() + f"http:\n  port: {other.port}\n"
    gateway_config.write_text(config, encoding="utf-8")
    base = f"http://127.0.0.1:{gateway.port}"
    options = ["serve", "--port", "0", "--gateway", base, "--web-dir", str(site_dir)]
    held = {"PROVGATE_TOKEN": token}
    console = _start([*options, *(["--token-file", str(file)] if with_file else [])], held)

    good = {"type": "context_reset", "ts": 1.0, "context_id": "c", "seq": 2}

    def page() -> dict:
        with _signed_in(_login_link(console)) as client:
            _wait_for(client, "connected")
            with client.stream("GET", "/api/events", timeout=60) as tab:
                lines = (line for line in tab.iter_lines() if line.startswith("data: "))
                events = map(json.loads, (line[6:] for line in lines))
                assert next(events)["gateway"]["dropped"] == 0
                loop.call_soon_threadsafe(gateway.send, {"type": "approval_requested", "seq": 1})
                loop.call_soon_threadsafe(gateway.send, good)
                told = next(e for e in events if e["type"] in ("link", "context_reset"))
                return told["gateway"]

    loop = asyncio.get_running_loop()
    try:
        link = await asyncio.to_thread(page)
        assert link["dropped"] == 1
        command = link["fix"].replace("GATEWAY_CONFIG", shlex.quote(str(gateway_config)))
        shell = _shell(command, {} if with_file else held)
        out, _ = await asyncio.to_thread(shell.communicate, timeout=60)
        assert shell.returncode == 0
        assert gateway.approvals[0]["approval_id"] in out
    finally:
        await other.stop()
        console.kill()
        console.communicate()
    assert not other.requests  # the config's port is another program's


@pytest.mark.e2e
def test_a_command_with_its_placeholder_left_in_starts_nothing(site_dir) -> None:
    fixes = fixes_for(GatewayAddress("127.0.0.1", 1), Launch(("--port", "0")))
    for command in (fixes.new_token, fixes.start_gateway):
        shell = _shell(command, {})
        out, _ = shell.communicate(timeout=60)
        assert shell.returncode != 0
        assert "login?code" not in out
