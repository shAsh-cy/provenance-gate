"""A console process, a browser session on it, and stand-ins for its gateway.

Responsibility: start ``provgate-console serve`` as a person would, open the
printed link, and give tests a tab's HTTP client and event stream (ADR 0078,
``schemas/console.schema.json``). ``CountingProxy`` counts the streams a real
gateway is asked for, and ``StubGateway`` sends what a real one cannot be made
to send. Nothing here imports ``provgate_console``.
"""

from __future__ import annotations

import contextlib
import json
import os
import pty
import queue
import re
import socket
import socketserver
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
from acceptance_kit import REPO, START_SECONDS, Json, Service, Stream, free_port, wait_until
from jsonschema import Draft202012Validator

SCHEMA = json.loads((REPO / "schemas/console.schema.json").read_text("utf-8"))
CSRF_HEADER = "X-Provgate-CSRF"
KEY_HEADER = "X-Provgate-Key"


def check(kind: str, body: Json) -> Json:
    """``body`` checked against one definition of the console's schema."""
    Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": f"#/$defs/{kind}"}).validate(body)
    return body


def error_of(response: httpx.Response) -> str:
    assert response.status_code >= 400, response.text
    return str(check("error", response.json())["error"])


def browser(origin: str) -> httpx.Client:
    """A client of ``origin``. A browser resolves ``*.localhost`` to this machine and the
    resolver may not, so it connects to 127.0.0.1 and names the origin in ``Host``."""
    url = httpx.URL(origin)
    address = f"{url.scheme}://127.0.0.1:{url.port}"
    return httpx.Client(base_url=address, headers={"Host": url.netloc.decode()}, timeout=20)


def page_key(login: httpx.Response) -> str:
    """The key in the fragment of the redirect, which a browser never sends anywhere."""
    location = httpx.URL(login.headers["location"])
    assert location.path == "/"
    assert not location.query
    name, _, key = location.fragment.partition("=")
    assert name == "key"
    assert len(key) >= 32
    return key


@dataclass
class Tab:
    """One browser session: a cookie jar, the page key, the CSRF token and the origin.

    ``http`` sends the page key with every request, as the page's script does.
    """

    base: str
    http: httpx.Client
    key: str
    csrf: str = ""
    streams: list[httpx.Client] = field(default_factory=list)

    def session(self) -> Json:
        response = self.http.get("/api/session")
        response.raise_for_status()
        return check("session", response.json())

    def link_state(self) -> str:
        return str(self.session()["gateway"]["state"])

    def await_link(self, state: str, seconds: float = 60.0) -> Json:
        wait_until(lambda: self.link_state() == state, f"link state {state}", seconds)
        return dict(self.session()["gateway"])

    def headers(self, **changes: str | None) -> dict[str, str]:
        """What the page sends with a POST; a change to None leaves the header out."""
        sent = {"Origin": self.base, CSRF_HEADER: self.csrf, **changes}
        return {name: value for name, value in sent.items() if value is not None}

    def resolve(self, approval_id: str, action: str = "approve", **changes: str | None):
        path = f"/api/approvals/{approval_id}/{action}"
        return self.http.post(path, headers=self.headers(**changes))

    def events(self) -> Stream:
        """Open the event stream of one more tab of this session."""
        client = browser(self.base)
        client.cookies = self.http.cookies
        client.headers[KEY_HEADER] = self.key
        self.streams.append(client)
        return Stream(client, "/api/events")

    def close(self) -> None:
        for client in (self.http, *self.streams):
            client.close()


class Console:
    """``provgate-console serve`` on an ephemeral port."""

    def __init__(
        self, root: Path, gateway: str, token: str | None, *options: str, port: int = 0
    ) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.port = port or free_port()
        script = Path(sys.executable).with_name("provgate-console")
        argv = [str(script), "serve", "--gateway", gateway]
        if "--plain-address" not in options:  # which chooses its port itself
            argv += ["--port", str(self.port)]
        argv += options
        # An empty HOME, so that a token file of the person running the tests is not found.
        env = {"HOME": str(root)} | ({} if token is None else {"PROVGATE_TOKEN": token})
        self._keyboard, terminal = pty.openpty()
        self.service = Service(argv, root / "console.log", env, stdin=terminal)
        os.close(terminal)
        self.tabs: list[Tab] = []

    def await_ready(self) -> Console:
        def linked() -> bool:
            process = self.service.process
            if process.poll() is not None:
                raise AssertionError(f"exited with {process.returncode}: {self.service.output()}")
            return bool(self._links())

        wait_until(linked, "login link", START_SECONDS)
        self.port = int(httpx.URL(self.origin).port or 0)
        self.service.await_port(self.port)
        return self

    @property
    def login_path(self) -> str:
        """The newest link on the terminal."""
        return self._links()[-1]

    @property
    def origin(self) -> str:
        """The address the operator is told to open, such as ``http://<name>.localhost:4317``."""
        found = re.findall(r"(https?://[\w.:-]+)/login\?code=", self.service.output())
        return str(found[-1])

    def _links(self) -> list[str]:
        # With the host in front: an access log may repeat the path of any request.
        return re.findall(r"https?://[\w.:-]+(/login\?code=[\w.~%-]+)", self.service.output())

    def press_enter(self) -> None:
        """Ask for a new link, as a person at the console's terminal does."""
        before = len(self._links())
        os.write(self._keyboard, b"\n")
        wait_until(lambda: len(self._links()) > before, "new login link")

    def anonymous(self) -> httpx.Client:
        return browser(self.origin)

    def log_in(self) -> Tab:
        """Open the newest printed link; it works once."""
        http = self.anonymous()
        response = http.get(self.login_path)
        assert response.is_redirect, f"{response.status_code}: {response.text}"
        tab = Tab(self.origin, http, page_key(response))
        http.headers[KEY_HEADER] = tab.key
        self.tabs.append(tab)
        tab.csrf = str(tab.session()["csrf"])
        return tab

    def rss_kb(self) -> int:
        status = Path(f"/proc/{self.service.process.pid}/status").read_text("utf-8")
        found = re.search(r"VmRSS:\s+(\d+)", status)
        assert found is not None
        return int(found.group(1))

    def stop(self) -> None:
        self.service.kill()
        os.close(self._keyboard)
        for tab in self.tabs:
            tab.close()


# ---- stand-ins for the gateway ------------------------------------------------------


class CountingProxy:
    """Forwards TCP to a gateway and counts the event streams and POSTs asked of it.

    The gateway checks the port in ``Host``, so the proxy writes its own there.
    """

    def __init__(self, target: int) -> None:
        self.streams = 0
        self.posts = 0
        proxy = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                with (
                    contextlib.suppress(OSError),
                    socket.create_connection(("127.0.0.1", target)) as upstream,
                ):
                    back = threading.Thread(target=_pump, args=(upstream, self.request))
                    back.start()
                    while data := self.request.recv(65536):
                        proxy.streams += data.count(b"GET /events")
                        proxy.posts += data.count(b"POST /")
                        upstream.sendall(data.replace(mine, theirs))
                    upstream.shutdown(socket.SHUT_WR)
                    back.join()

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        mine, theirs = (f"127.0.0.1:{port}".encode() for port in (self.port, target))
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._server.shutdown()
        # Not server_close: it would wait for connections the console still holds.
        self._server.socket.close()


def _pump(source: socket.socket, sink: socket.socket) -> None:
    with contextlib.suppress(OSError):
        while data := source.recv(65536):
            sink.sendall(data)
        sink.shutdown(socket.SHUT_WR)


class StubGateway:
    """Speaks just enough of the gateway's event contract, and sends what it is told to."""

    def __init__(self, schema_version: int = 1) -> None:
        self.hello: Json = {
            "type": "hello",
            "ts": time.time(),
            "seq": 0,
            "gateway_version": "9.9.9",
            "schema_version": schema_version,
            "mode": "B",
            "servers": ["bench"],
        }
        self._queue: queue.Queue[bytes | None] = queue.Queue()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                stub._answer(self)

            def log_message(self, format: str, *args: object) -> None:
                """Quiet: pytest prints what matters."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def _answer(self, request: BaseHTTPRequestHandler) -> None:
        streaming = request.path == "/events"
        request.send_response(200)
        kind = "text/event-stream" if streaming else "application/json"
        request.send_header("Content-Type", kind)
        body = b'{"approvals": []}'
        if not streaming:
            request.send_header("Content-Length", str(len(body)))
        request.end_headers()
        if not streaming:
            request.wfile.write(body)
            return
        with contextlib.suppress(OSError):
            request.wfile.write(sse(self.hello))
            while (chunk := self._queue.get()) is not None:
                request.wfile.write(chunk)

    def send(self, *events: Json) -> None:
        self._queue.put(b"".join(sse(event) for event in events))

    def close(self) -> None:
        self._queue.put(None)
        self._server.shutdown()
        self._server.socket.close()


def sse(event: Json) -> bytes:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()


def decision_event(seq: int, tool: str, filler: str = "") -> Json:
    return {
        "type": "decision",
        "ts": time.time(),
        "seq": seq,
        "decision_id": f"{seq:032x}",
        "context_id": "client:agent",
        "server": "bench",
        "tool": tool,
        "allowed": True,
        "rule": "kernel:allowed",
        "path": [{"source": filler, "label": _PUBLIC, "reason": "test"}] if filler else [],
    }


_PUBLIC: dict[str, Any] = {
    "integrity": "untrusted",
    "confidentiality": "public",
    "readers": None,
}


@contextlib.contextmanager
def silent_reader(tab: Tab) -> Iterator[socket.socket]:
    """A tab that opens its event stream and then never reads from it."""
    host, port = tab.base.removeprefix("http://").split(":")
    cookies = "; ".join(f"{name}={value}" for name, value in tab.http.cookies.items())
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.settimeout(30)
        sock.connect(("127.0.0.1", int(port)))
        head = f"GET /api/events HTTP/1.1\r\nHost: {host}:{port}\r\nCookie: {cookies}\r\n"
        head += f"{KEY_HEADER}: {tab.key}\r\n\r\n"
        sock.sendall(head.encode())
        assert b" 200 " in sock.recv(64)
        yield sock


IPV4_LOOPBACK, IPV6_LOOPBACK = "0100007F", "00000000000000000000000001000000"
"""127.0.0.1 and ::1 as ``/proc/net/tcp`` and ``tcp6`` print them."""


def has_ipv6_loopback() -> bool:
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET6) as probe:
        probe.bind(("::1", 0))
        return True
    return False


def listening_addresses(port: int) -> set[str]:
    """Local addresses with a listener on ``port``, as the kernel prints them."""
    found = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in Path(table).read_text("utf-8").splitlines()[1:]:
            columns = line.split()
            address, _, number = columns[1].rpartition(":")
            if int(number, 16) == port and columns[3] == "0A":
                found.add(address)
    return found
