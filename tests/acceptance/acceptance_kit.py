"""What every acceptance test needs: a real gateway process and real clients of it.

Responsibility: start ``provgate serve --http`` on an ephemeral port in front
of ``workbench.py``, approve its pins and issue tokens through the same
services the command line uses, open MCP clients against it, follow its event
stream, and read its audit log and the workbench journal. Everything here goes
through a documented interface (command line, HTTP, files under
``state_dir``). It must not decide or predict what the gateway decides.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Collection, Iterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from provgate import wire
from provgate.codecs.fides import FidesCodec
from provgate.gateway.labeljson import parse_label
from provgate.gateway.wiring import build_services
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, Label

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
START_SECONDS = 180.0
"""Upper bound on start-up on a loaded machine; reaching it is a failure, not a retry."""

type Json = dict[str, Any]

UNTRUSTED: Json = {"integrity": "untrusted", "confidentiality": "public", "readers": None}
TRUSTED_TOOL: Json = {"integrity": "trusted_tool", "confidentiality": "public", "readers": None}
USER: Json = {"integrity": "trusted_user", "confidentiality": "public", "readers": None}

SEND_EMAIL: Json = {
    "consequential": True,
    "recipient_args": [{"path": "$.to"}],
    "arg_roles": {"subject": "content", "body": "content"},
}
TOOLS: Json = {
    "read_note": {"consequential": False},
    "read_diary": {
        "consequential": False,
        "trusted": True,
        "result": {
            "integrity": "trusted_tool",
            "confidentiality": "user",
            "readers": ["alice@example.com"],
        },
    },
    "send_email": SEND_EMAIL,
    "publish": {"consequential": True, "open_world": True},
    # The kernel accepts any integrity here, so the operator's own rule decides.
    "announce": {"consequential": True, "open_world": True, "required_integrity": "untrusted"},
    "hang": {"consequential": False, "trusted": True, "result": {"integrity": "trusted_tool"}},
    "bulk": {"consequential": False},
    "crowd": {"consequential": False, "trusted": True, "result": {"integrity": "trusted_tool"}},
}


def wait_until[T](probe: Callable[[], T], what: str, seconds: float = 20.0) -> T:
    """The earliest truthy value of ``probe``; polling a condition, never a fixed sleep."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"no {what} within {seconds:.0f} s")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def answers(port: int) -> bool:
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 0.5):
        return True
    return False


class Service:
    """A child process with its output in a file. Stopped only by its own handle."""

    def __init__(
        self,
        argv: list[str],
        log: Path,
        env: Mapping[str, str] | None = None,
        stdin: int = subprocess.DEVNULL,
    ) -> None:
        self.log = log
        # A clean environment: no key or token of the person running the tests leaks in.
        base = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
        with log.open("ab") as out:
            self.process = subprocess.Popen(
                argv,
                stdin=stdin,
                stdout=out,
                stderr=subprocess.STDOUT,
                env={**base, "PYTHONUNBUFFERED": "1", **(env or {})},
                cwd=log.parent,
            )

    def output(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    def await_port(self, port: int) -> None:
        def ready() -> bool:
            if self.process.poll() is not None:
                raise AssertionError(f"exited with {self.process.returncode}: {self.output()}")
            return answers(port)

        wait_until(ready, f"listener on port {port}", START_SECONDS)

    def signal(self, number: int) -> None:
        self.process.send_signal(number)

    def wait(self, seconds: float) -> int:
        return self.process.wait(timeout=seconds)

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=20)


@dataclass
class Gateway:
    """One gateway configuration and the process serving it (restartable)."""

    root: Path
    config: Json
    port: int
    journal: Path
    limits: str = ""
    """Shell ``ulimit`` options the process is started under."""
    services: list[Service] = field(default_factory=list)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def config_path(self) -> Path:
        return self.root / "gateway.yaml"

    @property
    def audit_dir(self) -> Path:
        return self.root / "state" / "audit"

    @property
    def process(self) -> Service:
        return self.services[-1]

    def write_config(self) -> None:
        self.config_path.write_text(json.dumps(self.config), encoding="utf-8")

    def start(self) -> Gateway:
        self.write_config()
        argv = [sys.executable, "-m", "provgate.cli", "--config", str(self.config_path)]
        argv += ["serve", "--http", f"127.0.0.1:{self.port}"]
        if self.limits:
            argv = ["bash", "-c", f'ulimit {self.limits} && exec "$@"', "gateway", *argv]
        log = self.root / f"gateway-{len(self.services)}.log"
        self.services.append(Service(argv, log))
        self.process.await_port(self.port)
        return self

    def kill(self) -> None:
        """SIGKILL, as a crash or the OOM killer would."""
        self.process.kill()

    def token(self, name: str, *, operator: bool = False) -> str:
        """Issue a token and wait until the running gateway knows it: it rereads its
        token store at most once a second."""
        scope = "operator" if operator else "mcp"
        token = build_services(self.config_path).clients.add(name, scope)
        with self.operator(token) as http:
            wait_until(lambda: http.get("/approvals").status_code != 401, f"token of {name}")
        return token

    async def approve_pins(self, absent: Collection[str] = (), seconds: float = 90.0) -> None:
        """List until the gateway has seen every server, approve what it saw, and list
        again so that it exposes the approved tools.

        A listing may leave out a server that is still starting. One that never
        appears is an error here, unless the test names it in ``absent``.
        """
        pins = build_services(self.config_path).pins
        expected = [s["id"] for s in self.config["servers"] if s["id"] not in absent]
        deadline = time.monotonic() + seconds
        async with self.client(self.token("pinner")) as client:
            await client.list_tools()
            while unseen := [s for s in expected if pins.diff(s).manifest_sha256 is None]:
                if time.monotonic() > deadline:
                    break
                await asyncio.sleep(0.2)
                await client.list_tools()
            else:
                for server in expected:
                    pins.approve(server, pins.diff(server).manifest_sha256 or "")
                await client.list_tools()
        # Outside the client, whose task group would wrap it.
        log = self.process.output()[-2000:]
        assert not unseen, f"servers {unseen} did not appear in {seconds:.0f} s: {log}"

    @asynccontextmanager
    async def client(self, token: str, timeout: float = 120.0) -> AsyncIterator[Client]:
        headers = {"Authorization": f"Bearer {token}"}
        async with (
            httpx2.AsyncClient(headers=headers, timeout=timeout) as http,
            Client(
                streamable_http_client(self.base + "/mcp", http_client=http),
                cache=None,
                read_timeout_seconds=timeout,
            ) as client,
        ):
            yield client

    def operator(self, token: str) -> httpx.Client:
        return httpx.Client(
            base_url=self.base, headers={"Authorization": f"Bearer {token}"}, timeout=20
        )

    def journaled(self, tool: str | None = None) -> list[Json]:
        """Calls the upstream server received."""
        if not self.journal.exists():
            return []
        lines = [json.loads(line) for line in self.journal.read_text("utf-8").splitlines()]
        return [line for line in lines if tool is None or line["tool"] == tool]

    def audit(self) -> list[Json]:
        """Every whole record on disk, in order."""
        records: list[Json] = []
        for segment in sorted(self.audit_dir.rglob("*.jsonl")):
            for line in segment.read_text("utf-8").splitlines(keepends=True):
                if line.endswith("\n"):
                    records.append(json.loads(line))
        return records

    def audited(self, kind: str, **fields: object) -> Json:
        """The record of ``kind`` whose body has ``fields``; the log is flushed every 50 ms."""

        def find() -> Json | None:
            for record in self.audit():
                body = record["body"]
                if record["kind"] == kind and fields.items() <= body.items():
                    return dict(body)
            return None

        found = wait_until(find, f"{kind} audit record with {fields}")
        assert found is not None
        return found

    def audit_ok(self) -> bool:
        return build_services(self.config_path).audit.verify().ok


def gateway_config(mode: str, root: Path, port: int, **overrides: object) -> Json:
    journal = root / "journal.jsonl"
    server = {
        "id": "bench",
        "transport": {
            "kind": "stdio",
            "command": sys.executable,
            "args": [str(HERE / "workbench.py")],
            "env": {"WORKBENCH_JOURNAL": str(journal)},
            "sandbox": {"mode": "off"},
        },
        "tools": TOOLS,
    }
    return {
        "mode": mode,
        "state_dir": str(root / "state"),
        "principal": "alice@example.com",
        "policy": {"cedar_dir": str(REPO / "policies")},
        "approvals": {"per_minute": 1000},
        "http": {"port": port},
        "servers": [server],
        **overrides,
    }


def http_server(port: int, timeout_seconds: float = 30.0) -> Json:
    """The config entry of a workbench served over HTTP, with id ``web``."""
    url = f"http://127.0.0.1:{port}/mcp"
    transport = {"kind": "http", "url": url, "timeout_seconds": timeout_seconds}
    return {"id": "web", "transport": transport, "tools": TOOLS}


def start_http_server(root: Path, port: int) -> Service:
    journal = {"WORKBENCH_JOURNAL": str(root / "web-journal.jsonl")}
    argv = [sys.executable, str(HERE / "workbench.py"), str(port)]
    service = Service(argv, root / "web.log", journal)
    service.await_port(port)
    return service


def make_gateway(mode: str, root: Path, **overrides: object) -> Gateway:
    root.mkdir(parents=True, exist_ok=True)
    port = free_port()
    config = gateway_config(mode, root, port, **overrides)
    return Gateway(root, config, port, root / "journal.jsonl")


# ---- calls -------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    """A tool result as the client saw it."""

    is_error: bool
    text: str
    meta: Json

    @property
    def code(self) -> str | None:
        return self.meta.get(wire.ERROR_CODE)

    @property
    def decision_id(self) -> str:
        return str(self.meta[wire.DECISION_ID])

    @property
    def approval_id(self) -> str:
        return str(self.meta[wire.APPROVAL_REQUEST])


def mode_a_meta(
    labels: Mapping[str, Json], pc: Json = USER, extra: Mapping[str, Any] | None = None
) -> Json:
    """The ``_meta`` a mode A client sends (``provgate.wire``), through the published codec.

    ``labels`` is keyed by argument name, or by a JSONPath starting with ``$``. The
    root entry is the join of the rest, as the reference runtime sends it.
    """
    entries = {
        (name if name.startswith("$") else f"$['arguments']['{name}']"): parse_label(label)
        for name, label in labels.items()
    }
    root = Label.join_all(entries.values()) if entries else BOTTOM
    encoded = FidesCodec().encode(LabelMap.from_strings(entries, root))
    return {**encoded, wire.PC_LABEL: pc, **(extra or {})}


async def call(client: Client, tool: str, arguments: Json, meta: Json | None = None) -> Outcome:
    result = await client.call_tool(tool, arguments, meta=meta)  # type: ignore[arg-type]
    text = "".join(getattr(block, "text", "") for block in result.content)
    return Outcome(bool(result.is_error), text, dict(result.meta or {}))


def argument_names(sources: list[str]) -> list[str]:
    """Argument names of flow path sources such as ``arg $['body']`` (ADR 0077).

    A string of another form, such as ``pc``, is kept as it is. A name inside an
    argument (``$['body']['x']``) is another source, so it is kept too.
    """
    return sorted(
        re.sub(r"^(?:arg )?\$(?:\['arguments'\])?\['([^']+)'\]$", r"\1", s) for s in sources
    )


def fake_token() -> str:
    """A token of the form the gateway issues that no gateway knows."""
    return f"pgt_{secrets.token_urlsafe(32)}"


def email(to: str, body: str, subject: str = "Summary") -> Json:
    return {"to": to, "subject": subject, "body": body}


# ---- calls that can be told apart in the audit log -------------------------------------


def numbered_call(number: int) -> Json:
    """Parameters of a mode A call of ``read_note`` that its own decision can be found by.

    Its number is in the argument, which the server journals, and names the only
    reader of that argument's label, which the decision record keeps.
    """
    label = {**TRUSTED_TOOL, "confidentiality": "user", "readers": [f"call-{number}@example.com"]}
    arguments = {"name": str(number)}
    return {"name": "read_note", "arguments": arguments, "_meta": mode_a_meta({"name": label})}


def decided_calls(gateway: Gateway) -> set[int]:
    """Numbers of the calls with an allowed decision in the log."""
    found: set[int] = set()
    for record in gateway.audit():
        if record["kind"] == "decision" and record["body"]["allowed"]:
            for label in record["body"].get("arg_labels", {}).values():
                named = (re.fullmatch(r"call-(\d+)@.*", r) for r in label["readers"] or [])
                found.update(int(match.group(1)) for match in named if match)
    return found


def received_calls(gateway: Gateway) -> set[int]:
    """Numbers of the calls the server received."""
    return {int(line["arguments"]["name"]) for line in gateway.journaled("read_note")}


def audit_verify(gateway: Gateway) -> subprocess.CompletedProcess[str]:
    argv = [sys.executable, "-m", "provgate.cli", "--config", str(gateway.config_path)]
    return subprocess.run(
        [*argv, "audit", "verify"], capture_output=True, text=True, check=False, timeout=120
    )


# ---- a client on stdio ---------------------------------------------------------------


class StdioClient:
    """An MCP client of its own ``provgate serve``, on pipes, that shows every message."""

    def __init__(self, gateway: Gateway, name: str) -> None:
        self.answers: dict[object, Json] = {}
        self.notifications: list[str] = []
        self.log = gateway.root / f"{name}.log"
        argv = [sys.executable, "-m", "provgate.cli", "--config", str(gateway.config_path), "serve"]
        with self.log.open("wb") as log:
            self.process = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log
            )
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        hello = {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": name, "version": "1"},
        }
        self.server = self.ask("initialize", 120, **hello)
        self.send({"method": "notifications/initialized"})

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            with contextlib.suppress(ValueError):  # a line cut off by SIGKILL
                message = json.loads(line)
                if "id" in message:
                    self.answers[message["id"]] = message
                else:
                    self.notifications.append(message["method"])

    def send(self, message: Json) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        self.process.stdin.flush()

    def await_answers(self, wanted: set[object], seconds: float = 120.0) -> None:
        def answered() -> bool:
            if self.process.poll() is not None:
                raise AssertionError(f"the gateway exited: {self.log.read_text('utf-8')}")
            return wanted <= self.answers.keys()

        wait_until(answered, "answers", seconds)

    def begin(self, method: str, **params: object) -> str:
        """Send a request and go on without its answer."""
        number = f"{method}-{secrets.token_hex(4)}"
        self.send({"id": number, "method": method, "params": params})
        return number

    def ask(self, method: str, seconds: float, **params: object) -> Json:
        """The result of one request, whose answer must come within ``seconds``."""
        return self.result(self.begin(method, **params), seconds)

    def result(self, number: str, seconds: float) -> Json:
        self.await_answers({number}, seconds)
        return dict(self.answers.pop(number)["result"])

    def kill(self) -> None:
        self.process.kill()
        self.process.wait(20)
        self._reader.join(20)
        for pipe in (self.process.stdin, self.process.stdout):
            with contextlib.suppress(OSError):
                assert pipe is not None
                pipe.close()


# ---- event streams -----------------------------------------------------------------


class Stream:
    """A server-sent event stream read on a thread; events are kept in order."""

    def __init__(self, client: httpx.Client, path: str) -> None:
        self._client = client
        self.events: list[Json] = []
        self._lines: list[str] = []
        self.status = 0
        self.headers: Mapping[str, str] = {}
        self._opened = threading.Event()
        self._thread = threading.Thread(target=self._read, args=(path,), daemon=True)
        self._thread.start()
        assert self._opened.wait(30), f"no response to GET {path}"

    def _read(self, path: str) -> None:
        timeout = httpx.Timeout(20, read=None)
        with (
            contextlib.suppress(httpx.HTTPError, RuntimeError),
            self._client.stream("GET", path, timeout=timeout) as response,
        ):
            self.status, self.headers = response.status_code, dict(response.headers)
            self._opened.set()
            for line in response.iter_lines():
                self._lines.append(line)
                if line.startswith("data:"):
                    self.events.append(json.loads(line.removeprefix("data:")))
        self._opened.set()

    @property
    def raw(self) -> str:
        """Everything received so far."""
        return "\n".join(self._lines)

    @property
    def ended(self) -> bool:
        return not self._thread.is_alive()

    def find(self, kind: str, seconds: float = 20.0, **fields: object) -> Json:
        """The earliest event of ``kind`` with ``fields``, waiting for it if needed."""

        def match() -> Json | None:
            for event in list(self.events):
                if event.get("type") == kind and fields.items() <= event.items():
                    return event
            return None

        found = wait_until(match, f"{kind} event with {fields}", seconds)
        assert found is not None
        return found


@contextlib.contextmanager
def following(gateway: Gateway, token: str) -> Iterator[Stream]:
    """The gateway's own event stream, open for the block."""
    with gateway.operator(token) as http:
        stream = Stream(http, "/events")
        assert stream.status == 200
        stream.find("hello")
        yield stream


STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)
