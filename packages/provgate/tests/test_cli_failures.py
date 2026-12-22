"""Every ``provgate`` command, under every condition an operator meets when setting up.

``CASES`` is checked against the parser, so a new command without a case fails.
For each command and condition the case holds ``FAILS`` (the command must exit
non-zero with one sentence and a next step, and no traceback) or the reason why
the condition does not apply, and then the command must succeed under it.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import grp
import json
import os
import pwd
import re
import shlex
import socket
import ssl
import stat
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import ClassVar

import httpx2
import pytest
import uvicorn
from mcp_relay.errors import SandboxRefusedError, UpstreamError, UpstreamTimeout
from mcp_relay.sandbox.plan import Capabilities
from mcp_relay.transports.http import CertificateMismatchError
from mcp_relay.types import ToolDef
from mcp_relay.upstream import UpstreamIdentity
from provgate.audit.writer import AuditCorruptError
from provgate.cli import commands as commands_module
from provgate.cli import main, state_dir
from provgate.cli import services as services_module
from provgate.cli.commands import build_parser
from provgate.errors import ErrorCode, ProvgateError
from provgate.gateway import wiring
from provgate.gateway.wiring import build_services, build_stack, load
from provgate.pins.store import PinStoreImpl
from provgate.storage import FileStore

REPO = Path(__file__).resolve().parents[3]
FAILS = "fails"
FILES_ONLY = "works on the files in state_dir; it sends no token and calls no gateway"
IS_THE_GATEWAY = "it is the gateway; it reads no operator token and calls no other gateway"
WRONG_TOKEN = "pg_not-a-token-of-this-gateway"


@dataclass(frozen=True)
class Case:
    args: tuple[str, ...]
    no_config: str = FAILS
    missing_config: str = FAILS
    wrong_token: str = FILES_ONLY
    no_gateway: str = FILES_ONLY


def on_gateway(*args: str) -> Case:
    return Case(args, wrong_token=FAILS, no_gateway=FAILS)


CASES: dict[str, Case] = {
    "doctor": Case(
        (),
        no_config="it prints the sandbox table of this host and says the config checks are skipped",
        wrong_token="it checks the config and local files; it sends no token",
        no_gateway="it checks the config and local files; it calls no gateway",
    ),
    "serve": Case((), wrong_token=IS_THE_GATEWAY, no_gateway=IS_THE_GATEWAY),
    "pin list": Case(()),
    "pin approve": Case(("mail", "--sha256", "OBSERVED")),
    "pin diff": Case(("mail",)),
    "client add": Case(("agent",)),
    "client remove": Case(("existing",)),
    "context reset": on_gateway("client:agent"),
    "approvals list": on_gateway(),
    "approvals approve": on_gateway("a" * 32),
    "approvals deny": on_gateway("a" * 32),
    "audit verify": Case(()),
    "audit tail": Case(()),
}


ON_GATEWAY = [name for name, case in CASES.items() if case.wrong_token == FAILS]


def commands(parser: argparse.ArgumentParser, prefix: tuple[str, ...] = ()) -> Iterator[str]:
    """Every command the parser accepts, as typed."""
    groups = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not groups:
        yield " ".join(prefix)
    for group in groups:
        for name, child in group.choices.items():
            yield from commands(child, (*prefix, name))


COMMANDS = sorted(commands(build_parser()))


def test_every_command_has_a_case() -> None:
    assert sorted(CASES) == COMMANDS, "add the new command to CASES, with its conditions"


# ---- setup ------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


def _write_config(directory: Path) -> Path:
    path = directory / "gateway.yaml"
    config = {
        "state_dir": "state",
        "policy": {"cedar_dir": str(REPO / "policies")},
        "http": {"port": _free_port()},
    }
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


@dataclass(frozen=True)
class Site:
    """A config whose state holds one observed server, one client and an empty audit log."""

    config: Path
    observed: str
    client_token: str

    @property
    def address(self) -> str:
        return f"127.0.0.1:{load(self.config).config.http.port}"

    def argv(self, command: str) -> list[str]:
        args = [self.observed if a == "OBSERVED" else a for a in CASES[command].args]
        return [*command.split(), *args]


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Site:
    monkeypatch.delenv("PROVGATE_CONFIG", raising=False)
    monkeypatch.delenv("PROVGATE_TOKEN", raising=False)
    config = _write_config(tmp_path)
    pins = PinStoreImpl(FileStore(load(config).state_dir / "pins"))
    identity = UpstreamIdentity("http", url="https://mail.example/mcp")
    tools = [ToolDef("send", "Send mail.", {"type": "object"})]
    observed = pins.observe("mail", identity, tools).manifest_sha256
    assert observed is not None
    return Site(config, observed, build_services(config).clients.add("existing", "mcp"))


@pytest.fixture
def gateway(site: Site) -> Iterator[Site]:
    """The site's real gateway, its operator API listening on the configured port."""
    stack = build_stack(load(site.config))
    host, port = site.address.split(":")
    app = wiring._operator_app(stack.gateway)
    config = uvicorn.Config(app, host=host, port=int(port), log_level="error", lifespan="off")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    yield site
    server.should_exit = True
    thread.join(10)
    stack.close()


def assert_explained(code: int, err: str) -> tuple[str, str]:
    """One line on standard error, a sentence and a next step, and a non-zero exit code."""
    assert code != 0
    lines = err.splitlines()
    assert len(lines) == 1, err
    problem, separator, step = lines[0].partition(" Next: ")
    assert separator, err
    assert re.fullmatch(r"error: \S.*\S\.", problem), problem
    assert re.fullmatch(r"\S.*\S", step), step
    assert "Traceback" not in err
    for command in re.findall(r"`provgate ([^`]*)`", step):
        assert_pasteable(command, with_config="no config was given" not in problem)
    return problem, step


def assert_pasteable(command: str, *, with_config: bool) -> None:
    """The parser takes the suggested command, and it names the config that was given."""
    args = build_parser().parse_args(shlex.split(command))
    assert (args.config is not None) == with_config, command


def check(condition: str, command: str, code: int, output: tuple[str, str]) -> tuple[str, str]:
    expected = getattr(CASES[command], condition)
    if expected == FAILS:
        return assert_explained(code, output[1])
    assert (code, output[1]) == (0, ""), f"the case says {expected!r}, but the command failed"
    return "", ""


# ---- every command under every condition ------------------------------------------------


@pytest.mark.parametrize("command", COMMANDS)
def test_without_a_config(command: str, site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(site.argv(command))
    problem, step = check("no_config", command, code, capsys.readouterr())
    if problem:
        assert "no config" in problem
        assert "--config" in step
        assert "PROVGATE_CONFIG" in step


@pytest.mark.parametrize("command", COMMANDS)
def test_with_a_config_path_that_does_not_exist(
    command: str, site: Site, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--config", str(tmp_path / "absent.yaml"), *site.argv(command)])
    problem, _ = check("missing_config", command, code, capsys.readouterr())
    assert "absent.yaml does not exist" in problem


NOT_SERVE = [c for c in COMMANDS if c != "serve"]
"""``serve`` blocks when it succeeds. test_e2e_live_commands.py runs it for real, with
no other gateway running and a wrong token set."""


@pytest.mark.parametrize("command", NOT_SERVE)
def test_with_a_token_the_gateway_does_not_know(
    command: str,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gateway: Site = request.getfixturevalue("gateway" if command in ON_GATEWAY else "site")
    monkeypatch.setenv("PROVGATE_TOKEN", WRONG_TOKEN)
    code = main(["--config", str(gateway.config), *gateway.argv(command)])
    problem, step = check("wrong_token", command, code, capsys.readouterr())
    if problem:
        assert "does not accept the token" in problem
        assert "client add operator --operator" in step
        assert WRONG_TOKEN not in problem + step


@pytest.mark.parametrize("command", NOT_SERVE)
def test_with_no_gateway_running(
    command: str, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROVGATE_TOKEN", WRONG_TOKEN)
    code = main(["--config", str(site.config), *site.argv(command)])
    problem, step = check("no_gateway", command, code, capsys.readouterr())
    if problem:
        assert f"no gateway answers on {site.address}" in problem
        assert f"serve --http {site.address}" in step


# ---- commands on a running gateway ------------------------------------------------------


@pytest.mark.parametrize("command", ON_GATEWAY)
def test_without_a_token_the_variable_is_named(
    command: str, site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--config", str(site.config), *site.argv(command)])
    problem, step = assert_explained(code, capsys.readouterr().err)
    assert "PROVGATE_TOKEN is not set" in problem
    assert "client add operator --operator" in step


@pytest.mark.parametrize("command", ON_GATEWAY)
def test_a_client_token_is_told_apart_from_an_operator_token(
    command: str,
    gateway: Site,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROVGATE_TOKEN", gateway.client_token)
    code = main(["--config", str(gateway.config), *gateway.argv(command)])
    problem, _ = assert_explained(code, capsys.readouterr().err)
    assert "is a client token" in problem


def test_the_suggested_command_makes_approvals_list_work(
    gateway: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    listing = ["--config", str(gateway.config), "approvals", "list"]
    _, step = assert_explained(main(listing), capsys.readouterr().err)
    suggested = re.search(r"`provgate ([^`]+)`", step)
    assert suggested is not None
    assert main(shlex.split(suggested.group(1))) == 0
    token = re.search(r"^token: (\S+)$", capsys.readouterr().out, re.M)
    assert token is not None
    monkeypatch.setenv("PROVGATE_TOKEN", token.group(1))
    # A running gateway reads new tokens at most once a second.
    deadline = time.monotonic() + 10
    while main(listing) != 0 and time.monotonic() < deadline:
        time.sleep(0.1)
    assert "no pending approvals" in capsys.readouterr().out
    capsys.readouterr()
    for verb in ("approve", "deny"):
        code = main(["--config", str(gateway.config), "approvals", verb, "a" * 32])
        problem, step = assert_explained(code, capsys.readouterr().err)
        assert "no approval with this id" in problem
        assert "approvals list" in step
    assert main(["--config", str(gateway.config), "context", "reset", "client:x"]) == 0


def test_a_named_gateway_is_asked_and_the_configs_port_is_not(
    gateway: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """After ``serve --http`` another program can hold the config's port."""
    token = build_services(gateway.config).clients.add("ops", "operator")
    monkeypatch.setenv("PROVGATE_TOKEN", token)
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        other.setblocking(False)
        port = other.getsockname()[1]
        config = json.loads(gateway.config.read_text(encoding="utf-8"))
        moved = gateway.config.with_name("moved.yaml")
        moved.write_text(json.dumps({**config, "http": {"port": port}}), encoding="utf-8")
        ask = ["--config", str(moved)]
        named = ["--gateway", gateway.address]
        deadline = time.monotonic() + 10  # new tokens are read at most once a second
        while main([*ask, "approvals", "list", *named]) != 0 and time.monotonic() < deadline:
            time.sleep(0.1)
        out = capsys.readouterr().out
        assert f"no pending approvals on the gateway at {gateway.address}" in out
        assert main([*ask, "context", "reset", "client:x", *named]) == 0
        for verb in ("approve", "deny"):
            code = main([*ask, "approvals", verb, "a" * 32, *named])
            problem, step = assert_explained(code, capsys.readouterr().err)
            assert "no approval with this id" in problem
            assert f"approvals list --gateway {gateway.address}`" in step
        with pytest.raises(BlockingIOError):
            other.accept()


@pytest.mark.parametrize("token", ["pg_abc\n", "pg_abc def", "pg_\u00e9"])
def test_a_token_that_cannot_be_sent_is_not_repeated(
    token: str, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROVGATE_TOKEN", token)
    code = main(["--config", str(site.config), "approvals", "list"])
    problem, step = assert_explained(code, capsys.readouterr().err)
    assert "holds a space" in problem
    assert "pg_" not in problem + step


@pytest.mark.parametrize("bad", ["a b", "a/b", "a?b", "\u00e9", ""])
def test_an_id_that_cannot_be_sent_is_a_usage_error(
    bad: str, site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--config", str(site.config), "approvals", "deny", bad])
    problem, _ = assert_explained(code, capsys.readouterr().err)
    assert code == 2
    assert "the id" in problem


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, b"<html>", "is not a Provenance Gate gateway"),
        (404, b"Not Found", "is not a Provenance Gate gateway"),
        (401, b"\xff", "is not a Provenance Gate gateway"),
        (409, b'{"error": "approval_not_pending"}', "no longer pending"),
        (403, b'{"error": "forbidden_host"}', "HTTP 403 (forbidden_host)"),
        (500, b'{"error": "two words\\u001b"}', "is not a Provenance Gate gateway"),
    ],
)
def test_other_answers_on_the_port(
    status: int,
    body: bytes,
    expected: str,
    stub: Stub,
    site: Site,
    capsys: pytest.CaptureFixture[str],
) -> None:
    stub.status, stub.body = status, body
    problem, _ = explained(site, capsys, "approvals", "list")
    assert expected in problem


# ---- configs and state that cannot be used -----------------------------------------------


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"", "the document"),
        (b"version: 7\n", "version: "),
        (b"mode: B\n  bad: [\n", "not YAML at line 2"),
        (b"\xff\xfe\x00", "not YAML text"),
        (b"secrets_file: [hunter2]\n", "secrets_file: "),
    ],
)
@pytest.mark.parametrize("command", ["doctor", "pin list", "serve"])
def test_a_config_that_does_not_load(
    command: str, content: bytes, expected: str, site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    site.config.write_bytes(content)
    code = main(["--config", str(site.config), *command.split()])
    problem, _ = assert_explained(code, capsys.readouterr().err)
    assert expected in problem
    assert "hunter2" not in problem


def test_a_config_that_is_a_directory(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--config", str(tmp_path), "pin", "list"])
    problem, _ = assert_explained(code, capsys.readouterr().err)
    assert "cannot be read" in problem


@pytest.mark.parametrize("command", ["pin list", "client add", "audit verify", "serve"])
def test_a_state_dir_that_is_a_file(
    command: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(tmp_path)
    (tmp_path / "state").write_text("")
    code = main(["--config", str(config), *command.split(), *CASES[command].args])
    problem, step = assert_explained(code, capsys.readouterr().err)
    assert "state: " in problem
    assert "doctor" in step
    assert main(["--config", str(config), "doctor"]) == 1
    assert "the pin files cannot be read" in capsys.readouterr().out


@pytest.mark.parametrize("scope", [[], ["--operator"]])
def test_an_existing_client_name_says_how_to_replace_it(
    scope: list[str], site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    add = ["client", "add", "watcher"]
    assert main(["--config", str(site.config), *add, *scope]) == 0
    problem, step = explained(site, capsys, *add)
    assert "client watcher already exists" in problem
    commands = [shlex.split(c) for c in re.findall(r"`provgate ([^`]+)`", step)]
    assert [c[2:] for c in commands] == [["client", "remove", "watcher"], [*add, *scope]]
    assert [main(c) for c in commands] == [0, 0]


def test_a_missing_gateway_module_is_named(
    site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(services_module, "WIRING_MODULE", "provgate.gateway.no_such_wiring")
    problem, _ = assert_explained(
        main(["--config", str(site.config), "pin", "list"]), capsys.readouterr().err
    )
    assert "provgate.gateway.no_such_wiring" in problem


def test_failures_while_serving_are_explained(
    site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve = ["--config", str(site.config), "serve"]
    for raised, expected in (
        (
            AuditCorruptError("audit-000001.jsonl: last line is not a record"),
            "the audit log holds a line that is not a record",
        ),
        (KeyError("private"), "failed with KeyError"),
    ):

        def fail(_: object, exc: Exception = raised) -> int:
            raise exc

        monkeypatch.setattr(wiring.ConfiguredServices, "serve_stdio", fail)
        problem, _ = assert_explained(main(serve), capsys.readouterr().err)
        assert expected in problem
        assert "private" not in problem


def test_a_code_from_the_gateway_comes_with_its_meaning(
    site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for code in ErrorCode:

        def fail(_: object, code: ErrorCode = code) -> int:
            raise ProvgateError(code, "private detail")

        monkeypatch.setattr(wiring.ConfiguredServices, "serve_stdio", fail)
        problem, _ = explained(site, capsys, "serve")
        assert problem.startswith(f"error: {code.value}: ")
        assert "private" not in problem


def explained(
    site: Site, capsys: pytest.CaptureFixture[str], *argv: str, code: int = 1
) -> tuple[str, str]:
    capsys.readouterr()
    assert main(["--config", str(site.config), *argv]) == code
    printed = capsys.readouterr()
    assert printed.out == ""
    return assert_explained(code, printed.err)


# ---- answers that are not a gateway's ------------------------------------------------------

APPROVAL = {
    "approval_id": "a" * 32,
    "call_hash": "h",
    "context_id": "client:agent",
    "server": "mail",
    "tool": "send",
    "arguments": {"to": "bob"},
    "rule": "kernel:P-T",
    "path": [],
    "created_at": 1.0,
    "expires_at": 2.0,
    "status": "pending",
    "batched": 0,
}
STEP = {"source": "x", "label": {"integrity": "bogus"}, "reason": "r"}
JUNK = [
    [],
    "x",
    None,
    17,
    {},
    {"approvals": "x"},
    {"approvals": [{}]},
    {"approvals": [None]},
    {"approvals": [{**APPROVAL, "status": "made-up"}]},
    {"approvals": [{**APPROVAL, "path": [STEP]}]},
    {**APPROVAL, "status": "pending"},
    {**APPROVAL, "status": "approved", "approval_id": "b" * 32},
    {"approval_id": "a" * 32, "status": "approved"},
    {"approval_id": "a" * 32, "status": "denied"},
    {"context_id": "client:agent"},
    {"context_id": "client:other", "existed": True},
    {"context_id": "client:agent", "existed": "yes"},
]


class Stub(HTTPServer):
    """Answers every request on the site's port with one status, body and header set."""

    status = 200
    body = b""
    location = ""
    seen: ClassVar[list[str]] = []


class StubHandler(BaseHTTPRequestHandler):
    server: Stub

    def do_GET(self) -> None:
        self.server.seen.append(self.path)
        self.send_response(self.server.status)
        if self.server.location:
            self.send_header("Location", self.server.location)
        self.send_header("Content-Length", str(len(self.server.body)))
        self.end_headers()
        self.wfile.write(self.server.body)

    do_POST = do_GET  # noqa: N815

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def stub(site: Site, monkeypatch: pytest.MonkeyPatch) -> Iterator[Stub]:
    monkeypatch.setenv("PROVGATE_TOKEN", WRONG_TOKEN)
    host, port = site.address.split(":")
    with Stub((host, int(port)), StubHandler) as server:
        server.seen = []
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        yield server
        server.shutdown()
        thread.join(10)


@pytest.mark.parametrize("command", ON_GATEWAY)
def test_an_answer_in_another_shape_is_a_failure(
    command: str, stub: Stub, site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    for junk in JUNK:
        stub.body = json.dumps(junk).encode()
        problem, _ = explained(site, capsys, *site.argv(command))
        assert "is not a Provenance Gate gateway" in problem, junk
    stub.body = b"[" * 100_000
    problem, _ = explained(site, capsys, *site.argv(command))
    assert "is not a Provenance Gate gateway" in problem


def test_answers_in_the_gateways_shape_are_accepted(
    stub: Stub, site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    for argv, body, expected in (
        (["approvals", "list"], {"approvals": [APPROVAL]}, "pending   mail/send"),
        (["approvals", "approve", "a" * 32], {**APPROVAL, "status": "approved"}, "approved"),
        (["approvals", "deny", "a" * 32], {**APPROVAL, "status": "denied"}, "denied"),
        (
            ["context", "reset", "client:agent"],
            {"context_id": "client:agent", "existed": True},
            "reset client:agent",
        ),
    ):
        stub.body = json.dumps(body).encode()
        assert main(["--config", str(site.config), *argv]) == 0
        assert expected in capsys.readouterr().out


def test_only_pending_approvals_are_listed(
    stub: Stub, site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    others = [
        {**APPROVAL, "approval_id": status, "status": status}
        for status in ("approved", "denied", "expired", "used")
    ]
    stub.body = json.dumps({"approvals": [*others, APPROVAL]}).encode()
    assert main(["--config", str(site.config), "approvals", "list"]) == 0
    listed = [line.split()[0] for line in capsys.readouterr().out.splitlines() if line[0] != " "]
    assert listed == ["a" * 32]


@pytest.mark.parametrize("status", [200, 409])
@pytest.mark.parametrize("prefix", ["", "X-Slow: "])
def test_an_answer_that_arrives_byte_by_byte_has_an_overall_limit(
    prefix: str,
    status: int,
    site: Site,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("PROVGATE_TOKEN", WRONG_TOKEN)
    monkeypatch.setattr(wiring, "ANSWER_SECONDS", 1.0)
    host, port = site.address.split(":")
    head = f"HTTP/1.1 {status} X\r\n" + (prefix or "Content-Length: 5000\r\n\r\n")
    over = threading.Event()

    def drip(server: socket.socket) -> None:
        connection, _ = server.accept()
        with connection, contextlib.suppress(OSError):
            connection.sendall(head.encode())
            for _ in range(150):
                connection.sendall(b"1")
                if over.wait(0.1):
                    break

    with socket.create_server((host, int(port))) as server:
        thread = threading.Thread(target=drip, args=(server,))
        thread.start()
        started = time.monotonic()
        try:
            problem, _ = explained(site, capsys, "approvals", "list")
        finally:
            over.set()
            thread.join(10)
    assert "did not answer in time" in problem
    assert time.monotonic() - started < 10


def test_an_answer_has_a_size_limit(
    stub: Stub, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stub.body = json.dumps({"approvals": []}).encode()
    monkeypatch.setattr(wiring, "MAX_ANSWER_BYTES", len(stub.body))
    assert main(["--config", str(site.config), "approvals", "list"]) == 0
    stub.body += b" "
    assert "longer answer than" in explained(site, capsys, "approvals", "list")[0]


def test_the_token_follows_no_redirect_and_no_proxy(
    stub: Stub, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.delenv("no_proxy", raising=False)
    stub.status, stub.location = 302, f"http://{site.address}/elsewhere"
    problem, _ = explained(site, capsys, "approvals", "list")
    assert "is not a Provenance Gate gateway" in problem
    assert stub.seen == ["/approvals"]


@pytest.mark.parametrize("command", ON_GATEWAY)
def test_a_program_that_never_answers_is_not_called_absent(
    command: str, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PROVGATE_TOKEN", WRONG_TOKEN)
    monkeypatch.setattr(wiring, "ANSWER_SECONDS", 0.2)
    host, port = site.address.split(":")
    with socket.create_server((host, int(port))):
        problem, step = explained(site, capsys, *site.argv(command))
    assert "did not answer in time" in problem
    assert "stop that program" in step


# ---- serve ------------------------------------------------------------------------------


def test_serve_on_a_port_in_use(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    host, port = site.address.split(":")
    with socket.create_server((host, int(port))):
        problem, step = explained(site, capsys, "serve", "--http", site.address)
    assert f"another program already listens on {site.address}" in problem
    assert "choose another port" in step
    assert not (site.config.parent / "state" / "audit").exists(), "nothing was built"


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (PermissionError(errno.EACCES, "Permission denied"), "this user may not listen on"),
        (OSError(errno.EADDRNOTAVAIL, "no"), "has no address 127.0.0.1"),
        (OSError(errno.ENOBUFS, "no"), "cannot listen on 127.0.0.1:80"),
    ],
)
def test_serve_on_a_port_it_may_not_use(
    raised: OSError,
    expected: str,
    site: Site,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(*_: object, **__: object) -> socket.socket:
        raise raised

    monkeypatch.setattr("provgate.gateway.serving.socket.create_server", refuse)
    problem, _ = explained(site, capsys, "serve", "--http", "127.0.0.1:80")
    assert expected in problem


@pytest.mark.parametrize("port", ["99999", "0", "65536", "9" * 5000, "\u00b2", "x", ""])
def test_serve_on_a_port_that_does_not_exist(
    port: str, site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    problem, _ = explained(site, capsys, "serve", "--http", f"127.0.0.1:{port}", code=2)
    assert "--http takes" in problem


def test_a_port_out_of_range_in_the_config(
    site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The system drops the high bits of such a port, so the token would go to 99999 - 65536."""
    asked = []

    def connect(address: tuple[str, int], *args: object, **options: object) -> None:
        asked.append(address)
        raise ConnectionRefusedError

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setenv("PROVGATE_TOKEN", WRONG_TOKEN)
    for port in (99999, 65536, -1):
        site.config.write_text(json.dumps({"state_dir": "state", "http": {"port": port}}))
        assert "http.port" in explained(site, capsys, "approvals", "list")[0]
    assert asked == []


# ---- a step that names doctor leads to a doctor that finds the problem -------------------------


def _set(site: Site, **values: object) -> None:
    config = json.loads(site.config.read_text())
    site.config.write_text(json.dumps({**config, **values}))


def _server(**transport: object) -> list[object]:
    return [{"id": "s", "transport": transport}]


def _break(site: Site, name: str) -> None:
    state = site.config.parent / "state"
    empty = site.config.parent / "empty"
    empty.mkdir()
    match name:
        case "empty cedar_dir":
            _set(site, policy={"cedar_dir": "empty"})
        case "missing cedar_dir":
            _set(site, policy={"cedar_dir": "absent"})
        case "schema without policies":
            schema = (REPO / "policies" / "schema.cedarschema").read_text()
            (empty / "schema.cedarschema").write_text(schema)
            _set(site, policy={"cedar_dir": "empty"})
        case "missing secrets file":
            _set(site, secrets_file="absent")
        case "handle without secrets file":
            _set(site, servers=_server(kind="stdio", command="x", env={"K": "secret://k"}))
        case "plain http":
            _set(site, servers=_server(kind="http", url="http://mail.example/mcp"))
        case "short key":
            (state / "server.key").write_bytes(b"x")


@pytest.mark.parametrize(
    "broken",
    [
        "empty cedar_dir",
        "missing cedar_dir",
        "schema without policies",
        "missing secrets file",
        "handle without secrets file",
        "plain http",
        "short key",
    ],
)
def test_doctor_finds_what_stops_serve(
    broken: str, site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--config", str(site.config), "doctor"]) == 0
    _break(site, broken)
    _, step = explained(site, capsys, "serve")
    suggested = re.search(r"`provgate ([^`]+ doctor)`", step)
    assert suggested is not None, step
    assert main(shlex.split(suggested.group(1))) == 1
    assert re.search(r"^fail ", capsys.readouterr().out, re.M)


def test_doctor_finds_damaged_client_records_and_missing_server_files(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    sandbox = {"read_only": ["absent-dir"]}
    _set(site, servers=_server(kind="stdio", command="no-such-program", sandbox=sandbox))
    records = [p for p in (site.config.parent / "state" / "clients").rglob("*") if p.is_file()]
    assert records
    records[0].write_text("{}")
    assert "KeyError" in explained(site, capsys, "client", "add", "agent")[0]
    assert main(["--config", str(site.config), "doctor"]) == 1
    out = capsys.readouterr().out
    assert "client record is unusable (KeyError)" in out
    assert "no program 'no-such-program'" in out
    assert "absent-dir does not exist" in out


# ---- doctor and serve agree ---------------------------------------------------------------------

SANDBOX_OFF = {"mode": "off"}


def _stdio(server_id: str = "s", **transport: object) -> dict[str, object]:
    base = {"kind": "stdio", "command": sys.executable, "sandbox": SANDBOX_OFF}
    return {"id": server_id, "transport": {**base, **transport}}


def _http(url: str) -> dict[str, object]:
    return {"id": "web", "transport": {"kind": "http", "url": url}}


def _audit_garbage(state: Path) -> None:
    (state / "audit").mkdir(mode=0o700)
    (state / "audit" / "audit-00000000.jsonl").write_text("junk\n")


STATES: dict[str, Callable[[Path], object]] = {
    "audit is a file": lambda state: (state / "audit").write_text(""),
    "audit is closed": lambda state: (state / "audit").mkdir(mode=0),
    "audit is damaged": _audit_garbage,
    "clients is a file": lambda state: (state / "clients").write_text(""),
    "pins is a file": lambda state: (state / "pins").write_text(""),
    "state is closed": lambda state: state.chmod(0),
}
SERVERS: dict[str, list[dict[str, object]]] = {
    "duplicate id": [_stdio(), _stdio()],
    "missing program": [_stdio(command="/no/such/program")],
    "missing cwd": [_stdio(cwd="no-such-directory")],
}


def _tree(root: Path) -> dict[str, tuple[int, int, bytes]]:
    """Every path below ``root`` with its mode, change time and content."""
    found = {}
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        content = path.read_bytes() if path.is_file() and os.access(path, os.R_OK) else b""
        found[str(path)] = (info.st_mode, info.st_mtime_ns, content)
    return found


def _doctor_and_serve(config: Path, capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    """Doctor fails and writes nothing, then serve fails; what each says."""
    before = _tree(config.parent)
    capsys.readouterr()
    assert main(["--config", str(config), "doctor"]) == 1
    doctor = capsys.readouterr().out
    assert _tree(config.parent) == before
    code = main(["--config", str(config), "serve", "--http", f"127.0.0.1:{_free_port()}"])
    printed = capsys.readouterr()
    assert "Traceback" not in printed.err + printed.out
    errors = [line for line in printed.err.splitlines() if line.startswith("error: ")]
    return doctor, " ".join(assert_explained(code, "\n".join(errors)))


@pytest.mark.parametrize("name", STATES)
def test_doctor_fails_for_state_without_a_key_that_stops_serve(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(tmp_path)
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    STATES[name](state)
    try:
        doctor, _ = _doctor_and_serve(config, capsys)
    finally:
        state.chmod(0o700)
    assert re.search(r"^fail  (state files|audit log|clients) ", doctor, re.M), doctor


@pytest.fixture
def serve_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    """``serve`` starts and ends at once, so a test of what stops it cannot hang."""
    monkeypatch.setattr(wiring.GatewayServer, "run", lambda self, sockets: None)


def _state_of_mode(root: Path, mode: int) -> Path:
    state = root / "state"
    state.mkdir()
    state.chmod(mode)
    return state


@pytest.mark.usefixtures("serve_returns")
@pytest.mark.parametrize("mode", [0o775, 0o757, 0o722])
def test_serve_refuses_a_state_dir_that_others_can_write_to(
    mode: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(tmp_path)
    state = _state_of_mode(tmp_path, mode)
    doctor, served = _doctor_and_serve(config, capsys)
    said = f"{state} has mode {mode:o}, so other users can write to it"
    assert re.search(rf"^fail  state_dir +{re.escape(said)}", doctor, re.M), doctor
    assert said in served
    assert f"chmod 700 {state}" in served
    assert list(state.iterdir()) == [], "nothing is created in a directory that is refused"


@pytest.mark.usefixtures("serve_returns")
@pytest.mark.parametrize("kind", ["readable", "link"])
def test_doctor_and_serve_warn_about_a_state_dir_in_the_same_words(
    kind: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(tmp_path)
    if kind == "link":
        (tmp_path / "real").mkdir(mode=0o700)
        (tmp_path / "state").symlink_to("real")
    else:
        _state_of_mode(tmp_path, 0o755)
    assert main(["--config", str(config), "doctor"]) == 0
    warned = re.findall(r"^warn  state_dir +(.+)$", capsys.readouterr().out, re.M)
    assert len(warned) == 1
    assert ("symbolic link" if kind == "link" else "mode 755") in warned[0]
    assert main(["--config", str(config), "serve", "--http", f"127.0.0.1:{_free_port()}"]) == 0
    assert capsys.readouterr().err == f"warning: {warned[0]}\n"


@pytest.mark.usefixtures("serve_returns")
def test_a_link_does_not_hide_a_state_dir_that_others_can_write_to(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(tmp_path)
    _state_of_mode(tmp_path, 0o777).rename(tmp_path / "real")
    (tmp_path / "state").symlink_to("real")
    _, served = _doctor_and_serve(config, capsys)
    assert "other users can write to it" in served


# ---- who can change state_dir ------------------------------------------------------------------

READS = {"pin list", "pin diff", "approvals list", "audit verify", "audit tail"}
"""Commands that change nothing: they warn and go on."""
OTHERS_CAN_WRITE = "so other users can write to it"


def _loosen_entry(name: str) -> Callable[[Path], Path]:
    def loosen(state: Path) -> Path:
        entry = state / name
        if name.endswith(("key", "json")):
            entry.touch(mode=0o600)
        else:
            entry.mkdir(mode=0o700, parents=True, exist_ok=True)
        entry.chmod(entry.stat().st_mode | 0o022)
        return entry

    return loosen


def _loosen_parent(state: Path) -> Path:
    state.parent.chmod(0o777)
    return state.parent


def _loosen_link_target(state: Path) -> Path:
    shared = state.parent / "shared"
    shared.mkdir()
    (state / "contexts").rename(shared / "contexts")
    (state / "contexts").symlink_to("../shared/contexts")
    shared.chmod(0o777)
    return shared


LOOSE: dict[str, Callable[[Path], Path]] = {
    **{n: _loosen_entry(n) for n in ("pins", "clients", "contexts", "audit", "server.key")},
    "below pins": _loosen_entry("pins/deeper"),
    "parent": _loosen_parent,
    "parent of a linked entry": _loosen_link_target,
}


@pytest.fixture
def loose_site(site: Site) -> Iterator[Site]:
    (site.config.parent / "state" / "contexts").mkdir(mode=0o700)
    yield site
    site.config.parent.chmod(0o700)


@pytest.mark.usefixtures("serve_returns")
@pytest.mark.parametrize("name", LOOSE)
def test_serve_and_doctor_refuse_what_others_can_change(
    name: str, loose_site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    loose = LOOSE[name](loose_site.config.parent / "state")
    doctor, served = _doctor_and_serve(loose_site.config, capsys)
    said = re.search(rf"^fail  state_dir +({re.escape(str(loose))}\b.*); (.+)$", doctor, re.M)
    assert said is not None, doctor
    assert OTHERS_CAN_WRITE in said.group(1)
    assert said.group(1) in served
    assert said.group(2) == f"chmod go-w {loose}"
    assert said.group(2) in served
    loose.chmod(loose.stat().st_mode & ~0o022)
    assert main(["--config", str(loose_site.config), "doctor"]) == 0


@pytest.mark.parametrize("command", [c for c in COMMANDS if c not in ("serve", "doctor")])
def test_a_command_that_changes_something_is_refused_and_others_warn(
    command: str,
    gateway: Site,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = ["--config", str(gateway.config)]
    pins = gateway.config.parent / "state" / "pins"
    pins.chmod(0o777)
    before = _tree(gateway.config.parent)
    monkeypatch.setenv("PROVGATE_TOKEN", WRONG_TOKEN)
    code = main([*config, *gateway.argv(command)])
    lines = capsys.readouterr().err.splitlines()
    said = f"{pins} has mode 777, {OTHERS_CAN_WRITE}. Next: chmod go-w {pins}"
    if command in READS:
        assert lines[0] == f"warning: {said}"
        assert (code == 0) == (command not in ON_GATEWAY), "it goes on, to its own result"
    else:
        assert (code, lines) == (1, [f"error: {said}"])
        assert _tree(gateway.config.parent) == before


def test_a_state_dir_that_does_not_exist_yet_needs_a_safe_parent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(tmp_path)
    tmp_path.chmod(0o777)
    try:
        assert main(["--config", str(config), "client", "add", "agent"]) == 1
        assert OTHERS_CAN_WRITE in capsys.readouterr().err
        assert not (tmp_path / "state").exists()
        tmp_path.chmod(0o1777)
        assert main(["--config", str(config), "client", "add", "agent"]) == 0
        assert main(["--config", str(config), "doctor"]) == 0
    finally:
        tmp_path.chmod(0o700)


def _stat(mode: int, uid: int, gid: int = 0) -> os.stat_result:
    return os.stat_result((stat.S_IFDIR | mode, 0, 0, 0, uid, gid, 0, 0, 0, 0))


ME, OTHER, SHARED = os.getuid(), os.getuid() + 4321, 987654


@pytest.mark.parametrize(
    ("above", "below", "safe"),
    [
        (_stat(0o755, 0), _stat(0o700, ME), True),
        (_stat(0o1777, 0), _stat(0o700, ME), True),
        (_stat(0o1777, 0), None, True),
        (_stat(0o1777, 0), _stat(0o777, OTHER), False),
        (_stat(0o755, OTHER), _stat(0o700, ME), False),
        (_stat(0o775, ME, SHARED), _stat(0o700, ME), False),
        (_stat(0o775, ME, os.getgid()), _stat(0o700, ME), True),
    ],
    ids=["root", "tmp", "tmp, absent", "tmp, not ours", "not ours", "group", "private group"],
)
def test_which_parents_are_safe(
    above: os.stat_result,
    below: os.stat_result | None,
    safe: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    private = grp.struct_group(("me", "x", os.getgid(), []))
    monkeypatch.setattr(state_dir.pwd, "getpwuid", lambda _: _user("me"))
    monkeypatch.setattr(
        state_dir.grp,
        "getgrgid",
        lambda gid: private if gid == os.getgid() else grp.struct_group(("all", "x", gid, [])),
    )
    monkeypatch.setattr(state_dir, "_trusted", lambda: {ME, 0})
    monkeypatch.setattr(state_dir.pwd, "getpwall", list)
    monkeypatch.setattr(state_dir, "_has_acl", lambda _: False)
    check = contextlib.nullcontext() if safe else pytest.raises(state_dir.StateDirError)
    with check:
        state_dir._check_parent(Path("/above"), above, below)


def _user(name: str, uid: int = ME) -> pwd.struct_passwd:
    return pwd.struct_passwd((name, "x", uid, os.getgid(), "", "/", "/bin/sh"))


@pytest.mark.parametrize(
    ("members", "accounts", "private"),
    [
        ([], ["me"], True),
        (["me"], ["me"], True),
        (["me", "eve"], ["me"], False),
        ([], ["me", "eve"], False),
    ],
    ids=["alone", "listed", "another member", "another account's own group"],
)
def test_who_shares_the_private_group(
    members: list[str], accounts: list[str], private: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = grp.struct_group(("me", "x", os.getgid(), members))
    known = [_user(name, ME if name == "me" else OTHER) for name in accounts]
    monkeypatch.setattr(state_dir.pwd, "getpwuid", lambda _: _user("me"))
    monkeypatch.setattr(state_dir.pwd, "getpwall", lambda: known)
    monkeypatch.setattr(state_dir.grp, "getgrgid", lambda _: group)
    state_dir._accounts_of.cache_clear()
    assert state_dir._is_private(os.getgid()) == private


def test_the_accounts_are_listed_once_for_each_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    group, listed = grp.struct_group(("me", "x", os.getgid(), [])), []
    monkeypatch.setattr(state_dir.pwd, "getpwuid", lambda _: _user("me"))
    monkeypatch.setattr(state_dir.grp, "getgrgid", lambda _: group)
    monkeypatch.setattr(state_dir.pwd, "getpwall", lambda: listed.append(1) or [_user("me")])
    state = _state_of_mode(tmp_path, 0o700)
    for name in ("pins", "clients", "audit"):
        (state / name).mkdir()
        (state / name).chmod(0o770)
    state_dir.check_access(state)
    assert len(listed) == 1
    state_dir.check_access(state)
    assert len(listed) == 2


def test_a_directory_removed_during_the_check_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _state_of_mode(tmp_path, 0o700)
    (state / "contexts").mkdir(mode=0o700)

    def access(path: Path, _: int) -> bool:
        path.rmdir()
        return True

    monkeypatch.setattr(state_dir.os, "access", access)
    assert state_dir.check_access(state) is not None
    assert list(state.iterdir()) == []


def _give_write_access_to(uid: int, path: Path) -> None:
    """What ``setfacl -m u:UID:rwx`` does: owner, the named user, group, mask, others."""
    unnamed = 0xFFFFFFFF
    entries = [(1, 7, unnamed), (2, 7, uid), (4, 0, unnamed), (16, 7, unnamed), (32, 0, unnamed)]
    packed = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *e) for e in entries)
    try:
        os.setxattr(path, "system.posix_acl_access", packed)
    except OSError as exc:
        if exc.errno != errno.ENOTSUP:
            raise
        pytest.skip("this file system has no access control lists")


@pytest.mark.usefixtures("serve_returns")
@pytest.mark.parametrize("where", ["pins", "parent"])
def test_an_access_control_list_ends_the_private_group_exception(
    where: str, site: Site, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(state_dir, "_is_private", lambda _: True)
    root = site.config.parent
    loose = root if where == "parent" else root / "state" / "pins"
    loose.chmod(0o770)
    assert main(["--config", str(site.config), "doctor"]) == 0
    _give_write_access_to(65534, loose)
    doctor, served = _doctor_and_serve(site.config, capsys)
    assert str(loose) in served
    assert OTHERS_CAN_WRITE in served
    assert OTHERS_CAN_WRITE in doctor


@pytest.mark.usefixtures("serve_returns")
def test_a_very_deep_state_dir_is_refused_in_one_sentence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(tmp_path)
    inner = _state_of_mode(tmp_path, 0o700) / "pins"
    inner.mkdir(mode=0o700)
    held = os.open(inner, os.O_RDONLY)
    for _ in range(1500):  # longer than a path may be, so each is made in the one above
        os.mkdir("d", 0o700, dir_fd=held)
        below = os.open("d", os.O_RDONLY, dir_fd=held)
        os.close(held)
        held = below
    os.close(held)
    try:
        code = main(["--config", str(config), "client", "add", "agent"])
        problem, _ = assert_explained(code, capsys.readouterr().err)
        assert "nested more than 32 deep" in problem
        assert main(["--config", str(config), "doctor"]) == 1
        assert re.search(r"^fail  state_dir .* nested more", capsys.readouterr().out, re.M)
    finally:
        subprocess.run(["rm", "-rf", str(inner)], check=True)


@pytest.mark.usefixtures("serve_returns")
@pytest.mark.parametrize(
    ("source", "changes"),
    [
        (r"9p C:\134 rw,aname=drvfs;path=C:\;uid=1000;gid=1000;symlinkroot=/mnt/,cache=5", False),
        (r"9p C:\134 rw,aname=drvfs;path=C:\;uid=1000;gid=1000;metadata;symlinkroot=/mnt/", True),
        ("vfat /dev/sdb1 rw,fmask=0000,dmask=0000", False),
        ("ext4 /dev/sdd rw,discard", True),
    ],
)
@pytest.mark.parametrize("mode", [0o777, 0o755])
def test_the_advice_where_chmod_changes_nothing(
    source: str,
    changes: bool,
    mode: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The lines are from /proc/self/mountinfo, the device number is that of the test's files."""
    config = _write_config(tmp_path)
    device = _state_of_mode(tmp_path, mode).stat().st_dev
    mounts = tmp_path / "mountinfo"
    numbers = f"{os.major(device)}:{os.minor(device)}"
    mounts.write_text(f"80 1 8:99 / / rw - ext4 x rw\n129 80 {numbers} / /mnt/c rw - {source}\n")
    monkeypatch.setattr(state_dir, "_MOUNTS", mounts)
    main(["--config", str(config), "serve", "--http", f"127.0.0.1:{_free_port()}"])
    err = capsys.readouterr().err
    assert ("chmod 700" in err) == changes
    assert ("~/.local/state/provgate" in err) == (not changes)


def test_a_loop_of_links_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = _write_config(tmp_path)
    (tmp_path / "state").symlink_to("state")
    assert main(["--config", str(config), "doctor"]) == 1
    assert "symbolic links" in capsys.readouterr().out
    code = main(["--config", str(config), "client", "add", "agent"])
    assert_explained(code, capsys.readouterr().err)


@pytest.mark.usefixtures("serve_returns")
@pytest.mark.parametrize("umask", [0o002, 0o022, 0o077], ids=oct)
@pytest.mark.parametrize("setup", ["quickstart", "gateway-mode-a", "gateway-mode-b"])
def test_every_documented_setup_passes_the_check(
    setup: str,
    umask: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The gateway makes its own state_dir and everything in it: in a checkout, as the
    quickstart does, and below a home directory, as the example configs do."""
    monkeypatch.setattr(state_dir, "_is_private", lambda _: True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    before = os.umask(umask)
    try:
        (tmp_path / "home").mkdir()
        work = tmp_path / "checkout" / ".quickstart"
        work.mkdir(parents=True)
        config = _write_config(work)
        if setup != "quickstart":
            text = (REPO / "configs" / "examples" / f"{setup}.yaml").read_text(encoding="utf-8")
            named = re.search(r"^state_dir: (\S+)$", text, re.M)
            assert named is not None
            values = {**json.loads(config.read_text()), "state_dir": named.group(1)}
            config.write_text(json.dumps(values), encoding="utf-8")
        argv = ["--config", str(config)]
        assert main([*argv, "client", "add", "agent"]) == 0
        for _ in range(2):
            assert main([*argv, "serve", "--http", f"127.0.0.1:{_free_port()}"]) == 0
        PinStoreImpl(FileStore(load(config).state_dir / "pins")).observe(
            "mail", UpstreamIdentity("http", url="https://mail.example/mcp"), []
        )
        assert main([*argv, "audit", "verify"]) == 0
        printed = capsys.readouterr()
        assert (printed.err, "warning" in printed.out) == ("", False)
        assert main([*argv, "doctor"]) == 0
        assert re.search(r"^ok    state_dir ", capsys.readouterr().out, re.M)
    finally:
        os.umask(before)


@pytest.mark.parametrize("name", SERVERS)
def test_doctor_fails_for_a_server_that_stops_serve(
    name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(tmp_path)
    config.write_text(json.dumps({**json.loads(config.read_text()), "servers": SERVERS[name]}))
    doctor, served = _doctor_and_serve(config, capsys)
    assert re.search(r"^fail  server s ", doctor, re.M), doctor
    assert "the config's server s cannot be used: " in served
    assert "ExceptionGroup" not in served
    if name == "missing cwd":
        assert "no-such-directory: No such file or directory" in served


def test_a_required_sandbox_the_host_lacks_is_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config = _write_config(tmp_path)
    bare = Capabilities(0, False, False, False, False, False, False, False)
    monkeypatch.setattr(commands_module, "launch_capabilities", lambda: bare)
    for mode, code, level in (("required", 1, "fail"), ("best_effort", 0, "warn")):
        servers = [_stdio(sandbox={"mode": mode})]
        config.write_text(json.dumps({**json.loads(config.read_text()), "servers": servers}))
        assert main(["--config", str(config), "doctor"]) == code
        out = capsys.readouterr().out
        assert re.search(rf"^{level}  server s .*private_root", out, re.M), out


def test_an_unreachable_url_is_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config, port = _write_config(tmp_path), _free_port()
    servers = [_http(f"http://127.0.0.1:{port}/mcp")]
    config.write_text(json.dumps({**json.loads(config.read_text()), "servers": servers}))
    assert main(["--config", str(config), "doctor"]) == 0
    warned = f"cannot connect to 127.0.0.1:{port}: Connection refused"
    assert warned in capsys.readouterr().out


def test_doctor_writes_nothing(site: Site, tmp_path: Path) -> None:
    stack = build_stack(load(site.config))
    stack.audit.append("decision", {"i": 1})
    stack.close()
    empty = tmp_path / "elsewhere"
    empty.mkdir()
    for config in (site.config, _write_config(empty)):
        before = _tree(config.parent)
        assert main(["--config", str(config), "doctor"]) == 0
        assert _tree(config.parent) == before


# ---- why a server cannot be used ------------------------------------------------------------


def _raised(exc: Exception, cause: BaseException) -> Exception:
    exc.__cause__ = cause
    return exc


HTTP_500 = httpx2.HTTPStatusError(
    "x", request=httpx2.Request("GET", "http://h"), response=httpx2.Response(500)
)
REFUSED = _raised(OSError("All attempts failed"), ConnectionRefusedError(111, "Connect call"))
UNUSABLE = [
    (_raised(UpstreamError("m", "ConnectError"), REFUSED), "connection refused"),
    (_raised(UpstreamError("m", "X"), socket.gaierror(-2, "Name unknown")), "Name unknown"),
    (_raised(UpstreamError("m", "X"), HTTP_500), "HTTP 500"),
    (_raised(UpstreamError("m", "X"), ssl.SSLError(1, "bad")), "certificate"),
    (_raised(UpstreamError("m", "X"), CertificateMismatchError("not the pinned")), "the pinned"),
    (UpstreamTimeout("m", "timeout"), "did not answer in time"),
    (SandboxRefusedError("m", ("private_root",)), "private_root"),
    (_raised(UpstreamError("m", "X"), RuntimeError("sent by server")), "ended, or did not"),
]


@pytest.mark.parametrize(("raised", "expected"), UNUSABLE)
@pytest.mark.parametrize("grouped", [False, True])
def test_a_server_that_cannot_be_used_is_named_with_the_reason(
    raised: Exception,
    expected: str,
    grouped: bool,
    site: Site,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exc = ExceptionGroup("a", [ExceptionGroup("b", [raised])]) if grouped else raised

    def fail(_: object) -> int:
        raise exc

    monkeypatch.setattr(wiring.ConfiguredServices, "serve_stdio", fail)
    problem, _ = explained(site, capsys, "serve")
    assert "the config's server m cannot be used: " in problem
    assert expected in problem
    assert "ExceptionGroup" not in problem
    assert "sent by server" not in problem


# ---- failures that name their own fix -----------------------------------------------------------


def test_pin_approve_names_its_own_fix(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    _set(site, servers=[{"id": "other", "transport": {"kind": "stdio", "command": "x"}}])
    for command in (["pin", "approve", "nosuch", "--sha256", "a" * 64], ["pin", "diff", "nosuch"]):
        problem, step = explained(site, capsys, *command)
        assert "names no server nosuch" in problem
        assert "it names other" in step
    assert main(["--config", str(site.config), "pin", "diff", "other"]) == 0
    problem, step = explained(site, capsys, "pin", "approve", "other", "--sha256", "a" * 64)
    assert "has not seen a server other" in problem
    assert "the server has not answered so far" in problem
    assert "wait until the server is up" in step
    assert "Traceback" not in problem + step
    for command in (["pin", "diff", "other"], ["pin", "list"]):
        assert main(["--config", str(site.config), *command]) == 0
        shown = capsys.readouterr().out
        assert f"{problem.removeprefix('error: ')} Next: {step}" in shown
    assert "start the gateway" in step
    problem, step = explained(site, capsys, "pin", "approve", "mail", "--sha256", "zz")
    assert "not the one given" in problem
    assert "pin diff mail" in step


def test_pin_diff_prints_a_command_that_approves(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--config", str(site.config), "pin", "diff", "mail"]) == 0
    line = re.search(r"^approve it with: provgate (.+)$", capsys.readouterr().out, re.M)
    assert line is not None
    assert main(shlex.split(line.group(1))) == 0


def test_audit_arguments_are_checked(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    problem, step = explained(site, capsys, "audit", "verify", "--expected-head", "junk", code=2)
    assert "SEQ:HASH" in problem
    assert "audit verify" in step
    assert "number of records" in explained(site, capsys, "audit", "tail", "-n", "-1", code=2)[0]


@pytest.mark.parametrize("line", [b"not json", b"[]", b"{}", b'{"seq": "x"}'])
def test_a_damaged_audit_log_points_to_verify(
    line: bytes, site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    stack = build_stack(load(site.config))
    stack.audit.append("decision", {"i": 1})
    stack.close()
    segment = next((site.config.parent / "state" / "audit").glob("*.jsonl"))
    segment.write_bytes(segment.read_bytes() + line + b"\n")
    for command in (["audit", "tail"], ["serve"]):
        _, step = explained(site, capsys, *command)
        assert "audit verify" in step
    assert main(["--config", str(site.config), "audit", "verify"]) == 1
    assert "fail: " in capsys.readouterr().out
    assert main(["--config", str(site.config), "doctor"]) == 1
    assert "audit log" in capsys.readouterr().out


def test_client_names(site: Site, capsys: pytest.CaptureFixture[str]) -> None:
    problem, step = explained(site, capsys, "client", "add", "Bad Name", "--operator")
    assert "lowercase letters" in problem
    assert "client add my-client --operator" in step
    assert "client remove" not in step
    problem, step = explained(site, capsys, "client", "remove", "nobody")
    assert "no client named nobody" in problem
    assert "spelling" in step


def test_pin_list_prints_no_header_when_it_fails(
    site: Site, capsys: pytest.CaptureFixture[str]
) -> None:
    pins = [p for p in (site.config.parent / "state" / "pins").rglob("*") if p.is_file()]
    for path in pins:
        path.write_text("junk")
    explained(site, capsys, "pin", "list")
