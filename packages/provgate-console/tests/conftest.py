"""A scripted gateway and a running console, both on real loopback sockets.

Every test here also checks two things on its way out: the operator token is in
no response the console sent and in no log record at any level, and the page
key is in no response body and no log record.
"""

import asyncio
import contextlib
import contextvars
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from jsonschema import Draft202012Validator
from provgate_console.app import PLAIN_NAME, Console, Listen
from provgate_console.follower import Backoff, Follower
from provgate_console.gateway import GatewayClient
from provgate_console.hub import Hub
from provgate_console.link import GatewayAddress, Launch, fixes_for
from provgate_console.login import LoginGate
from provgate_console.server import ConsoleServer, bind
from provgate_console.site import Site
from provgate_console.token import OperatorToken

PATIENCE = 60.0
"""Seconds after which a wait is a hang. A test must not depend on a faster machine."""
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


# What the real page does with its key: take it out of the address, keep it per origin.
PAGE_SCRIPT = """
const given = new URLSearchParams(location.hash.slice(1)).get("key");
if (given) history.replaceState(null, "", location.pathname + location.search);
const accepted = (key) => fetch("/api/session", { headers: { "X-Provgate-Key": key } });
if (given && (await accepted(given)).ok) localStorage.setItem("provgate.key", given);
const answer = await accepted(localStorage.getItem("provgate.key") ?? "");
document.title = "session " + answer.status;
"""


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


asked_by_test = contextvars.ContextVar("asked_by_test", default=False)


class TestClient(httpx.AsyncClient):
    """The test's own client. The console's client is the same library in the same
    process, so what each logs is told apart by the context it logs from."""

    __test__ = False

    async def send(self, *args: Any, **kwargs: Any) -> httpx.Response:
        mark = asked_by_test.set(True)
        try:
            return await super().send(*args, **kwargs)
        finally:
            asked_by_test.reset(mark)


def mark_origin(record: logging.LogRecord) -> bool:
    record.asked_by_test = asked_by_test.get()
    return True


@dataclass
class Sent:
    """What the console under test sent, for the check at the end of each test."""

    heads: list[str] = field(default_factory=list)
    bodies: list[str] = field(default_factory=list)
    page_keys: set[str] = field(default_factory=set)

    @staticmethod
    def console_log(records: list[logging.LogRecord]) -> str:
        """All that was logged, the console's client library included, except by TestClient."""
        return "\n".join(
            record.getMessage() + (record.exc_text or "")
            for record in records
            if not record.asked_by_test  # type: ignore[attr-defined]
        )


class TabReader:
    def __init__(self, lines: AsyncIterator[str], schemas: Schemas, seen: Sent) -> None:
        self._lines = lines
        self._schemas = schemas
        self._seen = seen

    async def next(self, seconds: float = PATIENCE) -> dict[str, Any]:
        async with asyncio.timeout(seconds):
            async for line in self._lines:
                self._seen.bodies.append(line)
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    self._schemas.check_event(event)
                    return event
        raise EOFError

    async def until(self, state: str) -> dict[str, Any]:
        """The next ``link`` event with this state. The limit covers all events before it,
        since a link that never gets there still sends one for each attempt."""
        async with asyncio.timeout(PATIENCE):
            while True:
                event = await self.next()
                if event["type"] == "link" and event["gateway"]["state"] == state:
                    return event


@dataclass
class RunningConsole:
    listen: Listen
    login_path: str
    gate: LoginGate
    server: QuietServer
    hub: Hub
    follower: Follower
    schemas: Schemas
    seen: Sent
    task: asyncio.Task[None] = field(init=False)

    @property
    def base(self) -> str:
        return self.listen.origin

    @property
    def cookie_name(self) -> str:
        return self.listen.cookie_name

    def client(self, *, headers: Any = None, **options: Any) -> httpx.AsyncClient:
        """A client of the console's own name. Unlike a browser, Python asks the system
        to resolve it, so the client connects to the address and sends the name."""

        async def record(response: httpx.Response) -> None:
            self.seen.heads.append(repr(response.headers.raw))
            if "event-stream" not in response.headers.get("content-type", ""):
                self.seen.bodies.append((await response.aread()).decode("utf-8", "replace"))

        return TestClient(
            base_url=f"http://127.0.0.1:{self.listen.port}",
            headers={"host": self.listen.authority, **(headers or {})},
            trust_env=False,
            event_hooks={"response": [record]},
            **options,
        )

    @contextlib.asynccontextmanager
    async def signed_in(self) -> AsyncIterator[httpx.AsyncClient]:
        """A client with what the page has: cookie, page key, origin and CSRF token."""
        async with self.client() as client:
            opened = await client.get(self.login_path)
            assert opened.status_code == 303
            client.headers["x-provgate-key"] = self.page_key(opened)
            session = (await client.get("/api/session")).json()
            self.schemas.check("session", session)
            client.headers["origin"] = self.base
            client.headers["x-provgate-csrf"] = session["csrf"]
            yield client

    def page_key(self, opened: httpx.Response) -> str:
        key = opened.headers["location"].removeprefix("/#key=")
        assert len(key) == 43
        self.seen.page_keys.add(key)
        return key

    @contextlib.asynccontextmanager
    async def tab(self, client: httpx.AsyncClient) -> AsyncIterator[TabReader]:
        async with client.stream("GET", "/api/events") as response:
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            yield TabReader(response.aiter_lines(), self.schemas, self.seen)

    async def attempts_ended(self) -> None:
        """Return once the follower has ended, after which it connects no more."""
        assert self.follower._task is not None
        await asyncio.wait([self.follower._task], timeout=PATIENCE)
        assert self.follower._task.done()

    async def stop(self) -> None:
        self.server.should_exit = True
        await asyncio.wait_for(asyncio.shield(self.task), PATIENCE)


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
    """Collects what the console sent, for the two checks above."""
    caplog.set_level(logging.DEBUG)
    caplog.handler.addFilter(mark_origin)
    sent = Sent()
    yield sent
    caplog.handler.removeFilter(mark_origin)
    records = caplog.get_records("call")
    assert TOKEN not in "\n".join(sent.heads + sent.bodies)
    logged = "\n".join(record.getMessage() + (record.exc_text or "") for record in records)
    assert TOKEN not in logged
    for key in sent.page_keys:
        assert key not in "\n".join(sent.bodies)
        assert key not in sent.console_log(records)


@pytest.fixture
def site_dir(tmp_path: Path) -> Path:
    root = tmp_path / "dist"
    for name, text in {
        "index.html": "<!doctype html><title>console</title>"
        '<script type="module" src="/assets/main-abc.js"></script>',
        "assets/main-abc.js": PAGE_SCRIPT,
        "data/bench.json": '{"schema":"provgate.bench/1"}',
        ".vite/manifest.json": "{}",
        "notes.txt": "x",
    }.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    (root / "escape.json").symlink_to(tmp_path / "secret.txt")
    return root


@pytest.fixture
async def gateway():
    fake = FakeGateway()
    await fake.start()
    yield fake
    await fake.stop()


type ConsoleFactory = Callable[..., Any]


@pytest.fixture
async def start_console(gateway: FakeGateway, site_dir: Path, schemas: Schemas, seen: Sent):
    running: list[RunningConsole] = []

    async def start(
        *,
        token: str | None = TOKEN,
        hub: Hub | None = None,
        web: Path | None = None,
        port: int = 0,
        plain: bool = False,
        hello_seconds: float = PATIENCE,
        **client: Any,
    ) -> RunningConsole:
        sockets = bind(port, both=not plain)
        port = sockets[0].getsockname()[1]
        listen = Listen(PLAIN_NAME, port) if plain else Listen.fresh(port)
        address = GatewayAddress("127.0.0.1", gateway.port)
        held = None if token is None else OperatorToken(token)
        gateway_client = None if held is None else GatewayClient(address, held, **client)
        tabs = hub or Hub()
        login = LoginGate()
        follower = Follower(
            client=gateway_client,
            hub=tabs,
            url=address.url,
            fixes=fixes_for(address, Launch(("--port", str(listen.port)))),
            backoff=Backoff(base=0.05, ceiling=0.2),
            hello_seconds=hello_seconds,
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
        up = RunningConsole(listen, login.new_path(), login, server, tabs, follower, schemas, seen)
        up.task = asyncio.create_task(server.serve(sockets=sockets))
        await asyncio.wait_for(ready.wait(), PATIENCE)
        running.append(up)
        return up

    yield start
    for console in running:
        await console.stop()
