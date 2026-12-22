"""A scripted gateway and a running console, both on real loopback sockets.

Every test here also checks one thing on its way out: the operator token is in
no response the console sent and in no log record at any level.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from jsonschema import Draft202012Validator
from provgate_console.app import Console, Listen
from provgate_console.follower import Backoff, Follower
from provgate_console.gateway import GatewayClient
from provgate_console.hub import Hub
from provgate_console.link import GatewayAddress, fixes_for
from provgate_console.login import LoginGate
from provgate_console.server import ConsoleServer, bind
from provgate_console.site import Site
from provgate_console.token import OperatorToken

TOKEN = "pgt_console-test-token-0123456789"
SCHEMAS = Path(__file__).parents[3] / "schemas"
LABEL = {"integrity": "untrusted", "confidentiality": "user", "readers": ["alice"]}
APPROVAL: dict[str, Any] = {
    "approval_id": "a1",
    "call_hash": "h",
    "context_id": "client:agent",
    "server": "mail",
    "tool": "send",
    "arguments": {"to": "bob", "note": "a lone surrogate: \ud800"},
    "rule": "kernel:P-T",
    "path": [{"source": "$['to']", "label": LABEL, "reason": "below trusted_tool"}],
    "created_at": 1.0,
    "expires_at": 121.0,
    "status": "pending",
    "batched": 0,
}


def _load(name: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / name).read_text(encoding="utf-8"))


class Schemas:
    """Validators for the shared contracts."""

    def __init__(self) -> None:
        self.console = _load("console.schema.json")
        self.events = _load("events.schema.json")
        self._events = Draft202012Validator(self.events)

    def check(self, kind: str, value: object) -> None:
        Draft202012Validator({**self.console, "oneOf": [{"$ref": f"#/$defs/{kind}"}]}).validate(
            value
        )

    def check_event(self, event: dict[str, Any]) -> None:
        if event["type"] == "link":
            self.check("link_event", event)
        else:
            self._events.validate(event)


class FakeGateway:
    """Speaks just enough HTTP to act as a gateway that is well, wrong or hostile."""

    def __init__(self) -> None:
        self.port = 0
        self.hello: dict[str, Any] = {
            "type": "hello",
            "ts": 1.0,
            "seq": 0,
            "gateway_version": "0.1.0",
            "schema_version": 1,
            "mode": "B",
            "servers": ["mail"],
        }
        self.token = TOKEN
        self.approvals = [dict(APPROVAL)]
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.raw: dict[str, bytes] = {}  # path -> the whole response, sent as it is
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self.streams: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for writer in self._writers:
            writer.transport.abort()
        await asyncio.sleep(0)
        self._server = None
        self.streams.clear()

    def count(self, path: str) -> int:
        return sum(1 for seen, _ in self.requests if seen == path)

    def send(self, event: dict[str, Any]) -> None:
        self.send_raw(b"data: " + json.dumps(event).encode() + b"\n\n")

    def send_raw(self, data: bytes) -> None:
        for writer in self.streams:
            writer.write(data)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
                path = head[0].split(" ")[1]
                headers = dict(line.lower().split(": ", 1) for line in head[1:] if line)
                headers["authorization"] = next(
                    (h[15:] for h in head if h.lower().startswith("authorization: ")), ""
                )
                self.requests.append((path, headers))
                self._answer(path, headers, writer)
                await writer.drain()

    def _answer(self, path: str, headers: dict[str, str], writer: asyncio.StreamWriter) -> None:
        if path in self.raw:
            writer.write(self.raw[path])
        elif headers["authorization"] != f"Bearer {self.token}":
            writer.write(self.json(401, {"error": "unauthorized"}))
        elif path == "/events":
            writer.write(
                b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream; charset=utf-8\r\n\r\n"
            )
            self.streams.add(writer)
            writer.write(b"data: " + json.dumps(self.hello).encode() + b"\n\n")
        elif path == "/approvals":
            writer.write(self.json(200, {"approvals": self.approvals}))
        else:
            writer.write(self._resolve(path))

    def _resolve(self, path: str) -> bytes:
        _, _, approval_id, action = path.split("/")
        for approval in self.approvals:
            if approval["approval_id"] == approval_id:
                if approval["status"] != "pending":
                    return self.json(409, {"error": "approval_not_pending"})
                approval["status"] = {"approve": "approved", "deny": "denied"}[action]
                return self.json(200, approval)
        return self.json(404, {"error": "unknown_approval"})

    @staticmethod
    def json(status: int, value: object) -> bytes:
        body = json.dumps(value).encode()
        head = f"HTTP/1.1 {status} X\r\ncontent-type: application/json\r\n"
        return f"{head}content-length: {len(body)}\r\n\r\n".encode() + body


class QuietServer(ConsoleServer):
    """The real server, leaving pytest's signal handlers alone."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


class TabReader:
    def __init__(self, lines: AsyncIterator[str], schemas: Schemas, seen: list[str]) -> None:
        self._lines = lines
        self._schemas = schemas
        self._seen = seen

    async def next(self, seconds: float = 5) -> dict[str, Any]:
        async with asyncio.timeout(seconds):
            async for line in self._lines:
                self._seen.append(line)
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    self._schemas.check_event(event)
                    return event
        raise EOFError

    async def until(self, state: str) -> dict[str, Any]:
        while True:
            event = await self.next()
            if event["type"] == "link" and event["gateway"]["state"] == state:
                return event


@dataclass
class RunningConsole:
    base: str
    login_path: str
    cookie_name: str
    server: QuietServer
    hub: Hub
    follower: Follower
    schemas: Schemas
    seen: list[str]
    task: asyncio.Task[None] = field(init=False)

    def client(self, **options: Any) -> httpx.AsyncClient:
        async def record(response: httpx.Response) -> None:
            self.seen.append(repr(response.headers.raw))
            if "event-stream" not in response.headers.get("content-type", ""):
                self.seen.append((await response.aread()).decode("utf-8", "replace"))

        return httpx.AsyncClient(
            base_url=self.base, trust_env=False, event_hooks={"response": [record]}, **options
        )

    @contextlib.asynccontextmanager
    async def signed_in(self) -> AsyncIterator[httpx.AsyncClient]:
        """A client with the session cookie, the origin and the CSRF header of the page."""
        async with self.client() as client:
            assert (await client.get(self.login_path)).status_code == 303
            session = (await client.get("/api/session")).json()
            self.schemas.check("session", session)
            client.headers["origin"] = self.base
            client.headers["x-provgate-csrf"] = session["csrf"]
            yield client

    @contextlib.asynccontextmanager
    async def tab(self, client: httpx.AsyncClient) -> AsyncIterator[TabReader]:
        async with client.stream("GET", "/api/events") as response:
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            yield TabReader(response.aiter_lines(), self.schemas, self.seen)

    async def stop(self) -> None:
        self.server.should_exit = True
        await asyncio.wait_for(asyncio.shield(self.task), 10)


@pytest.fixture
def token() -> str:
    return TOKEN


@pytest.fixture
def approval() -> dict[str, Any]:
    return dict(APPROVAL)


@pytest.fixture
def schemas() -> Schemas:
    return Schemas()


@pytest.fixture(autouse=True)
def seen(caplog: pytest.LogCaptureFixture):
    """Collects what the console sent; the token must be in none of it, nor in a log."""
    caplog.set_level(logging.DEBUG)
    sent: list[str] = []
    yield sent
    assert TOKEN not in "\n".join(sent)
    for record in caplog.get_records("call"):
        assert TOKEN not in record.getMessage()
        assert TOKEN not in (record.exc_text or "")


@pytest.fixture
def site_dir(tmp_path: Path) -> Path:
    root = tmp_path / "dist"
    for name, text in {
        "index.html": "<!doctype html><title>console</title>",
        "assets/main-abc.js": "export {};",
        "data/bench.json": '{"schema":"provgate.bench/1"}',
        ".vite/manifest.json": "{}",
        "notes.bin": "x",
    }.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    (root / "escape.txt").symlink_to(tmp_path / "secret.txt")
    return root


@pytest.fixture
async def gateway():
    fake = FakeGateway()
    await fake.start()
    yield fake
    await fake.stop()


type ConsoleFactory = Callable[..., Any]


@pytest.fixture
async def start_console(gateway: FakeGateway, site_dir: Path, schemas: Schemas, seen: list[str]):
    running: list[RunningConsole] = []

    async def start(
        *, token: str | None = TOKEN, hub: Hub | None = None, web: Path | None = None, **client: Any
    ) -> RunningConsole:
        sock = bind("127.0.0.1", 0)
        listen = Listen("127.0.0.1", sock.getsockname()[1])
        address = GatewayAddress("127.0.0.1", gateway.port)
        held = None if token is None else OperatorToken(token)
        gateway_client = None if held is None else GatewayClient(address, held, **client)
        tabs = hub or Hub()
        login = LoginGate()
        follower = Follower(
            client=gateway_client,
            hub=tabs,
            url=address.url,
            fixes=fixes_for(address, listen.port),
            backoff=Backoff(base=0.05, ceiling=0.2),
            hello_seconds=1.0,
        )
        console = Console(
            listen=listen,
            login=login,
            hub=tabs,
            follower=follower,
            client=gateway_client,
            site=Site(web or site_dir),
            keepalive_seconds=0.2,
        )
        ready = asyncio.Event()
        server = QuietServer(console, ready.set)
        base = f"http://127.0.0.1:{listen.port}"
        up = RunningConsole(
            base, login.path(), listen.cookie_name, server, tabs, follower, schemas, seen
        )
        up.task = asyncio.create_task(server.serve(sockets=[sock]))
        await asyncio.wait_for(ready.wait(), 5)
        running.append(up)
        return up

    yield start
    for console in running:
        await console.stop()
