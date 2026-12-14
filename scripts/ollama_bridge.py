"""HTTP bridge from WSL to an Ollama server that listens only on the Windows host's loopback.

Responsibility: listen on 127.0.0.1 inside WSL (port 11434 unless told
otherwise) and forward each request to ``http://127.0.0.1:11434`` on the
Windows host by running the Windows ``curl.exe`` through WSL interop, then
return its status, content type and body. It forwards only the method, the
path, the Content-Type header and the body. It forwards only the read and
generation endpoints the project uses (``ENDPOINTS``) and refuses every other
one with 403, so nothing reaching it can pull, push, create, copy or delete a
model; it refuses any path that could change the target (``..``, ``@``,
``\\``, a scheme, URL globbing characters, control characters), so it can
never reach a host other than the Windows loopback Ollama. Ollama refuses
browser requests by their ``Origin`` header, which the bridge does not
forward, so the bridge itself refuses any request with an ``Origin`` header or
a ``Host`` other than a loopback name, which a web page, or one that rebinds
its DNS name to the loopback address, would send. A request body
with ``"stream": true`` is refused with 400; a native request that leaves
``stream`` out gets the whole stream buffered and returned at once. It logs
the method, the path without its query, the status and the time taken; never
a header, a body or a query string. It must not change the host's
configuration. ADR 0065 records why it exists and the host-side fix that
makes it unnecessary.

Run it in the foreground with ``make ollama-bridge``, or in the background with
``nohup uv run --frozen python scripts/ollama_bridge.py > bench/state/ollama-bridge.log 2>&1 &``
and point ``OLLAMA_BASE_URL`` at ``http://127.0.0.1:11434``.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TARGET = "http://127.0.0.1:11434"
"""The only place requests go: Windows' own loopback, as Windows curl sees it."""
WINDOWS_CURL = "/mnt/c/Windows/System32/curl.exe"
DEFAULT_PORT = 11434
ALLOWED_PREFIXES = ("/api/", "/v1/")
METHODS = frozenset({"GET", "POST", "HEAD"})
ENDPOINTS = frozenset(
    {
        ("GET", "/api/tags"),
        ("GET", "/api/ps"),
        ("GET", "/api/version"),
        ("GET", "/v1/models"),
        ("POST", "/api/chat"),
        ("POST", "/api/generate"),
        ("POST", "/api/show"),
        ("POST", "/v1/chat/completions"),
    }
)
"""(method, path) pairs forwarded; HEAD is allowed wherever GET is."""
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]"})
MAX_BODY_BYTES = 16 * 1024 * 1024
TIMEOUT_SECONDS = 900
CONNECT_RETRIES = 6
RETRY_PAUSE_SECONDS = 2.0  # doubled after each attempt, at most RETRY_PAUSE_CAP
RETRY_PAUSE_CAP = 30.0
CURL_COULDNT_CONNECT = 7  # curl exit code: the connection was never made
SAFE_PATH = re.compile(r"^/[A-Za-z0-9._~/\-]*(\?[A-Za-z0-9._~=&%\-:,+]*)?$")
STATUS_LINE = re.compile(r"^(\d{3}) ?(.*)$")

log = logging.getLogger("ollama_bridge")


class BridgeError(Exception):
    """A request the bridge refuses. ``status`` is sent back; the message is fixed text."""

    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class Reply:
    status: int
    content_type: str
    body: bytes


def check_path(path: str) -> str:
    """The path if the bridge may forward it; raises BridgeError otherwise."""
    if not path.startswith(ALLOWED_PREFIXES):
        raise BridgeError(HTTPStatus.FORBIDDEN, "only /api/ and /v1/ paths are forwarded")
    if ".." in path or not SAFE_PATH.match(path):
        raise BridgeError(HTTPStatus.BAD_REQUEST, "path has characters the bridge does not forward")
    return path


def check_endpoint(method: str, path: str) -> None:
    """Raise BridgeError unless ``method`` on ``path`` (without its query) is in ENDPOINTS."""
    bare = path.split("?", 1)[0]
    if (("GET" if method == "HEAD" else method), bare) not in ENDPOINTS:
        raise BridgeError(HTTPStatus.FORBIDDEN, "endpoint not forwarded")


def check_origin(host: str | None, origin: str | None) -> None:
    """Refuse a browser's request: one with an Origin header or a non-loopback Host."""
    if origin is not None:
        raise BridgeError(HTTPStatus.FORBIDDEN, "requests with an Origin header are not forwarded")
    name = host or ""
    if not name.endswith("]"):
        name = name.rsplit(":", 1)[0]  # drop the port
    if name not in LOOPBACK_HOSTS:
        raise BridgeError(HTTPStatus.FORBIDDEN, "Host is not a loopback name")


def check_body(body: bytes) -> None:
    """Refuse an explicit streaming request: the bridge returns whole responses only."""
    if len(body) > MAX_BODY_BYTES:
        raise BridgeError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body too large")
    if not body:
        return
    try:
        document = json.loads(body)
    except ValueError:
        return
    if isinstance(document, dict) and document.get("stream") is True:
        raise BridgeError(HTTPStatus.BAD_REQUEST, "streaming requests are not forwarded")


def curl_argv(curl: str, method: str, path: str, content_type: str | None) -> list[str]:
    """argv for one forwarded request. The URL is always TARGET plus a checked path."""
    argv = [
        curl,
        "-q",  # ignore any curlrc on the host
        "--silent",
        "--show-error",
        "--globoff",
        "--noproxy",
        "*",
        "--max-time",
        str(TIMEOUT_SECONDS),
        "--request",
        method,
        "--output",
        "-",
        "--write-out",
        "%{stderr}%{http_code} %{content_type}",
    ]
    if method == "HEAD":
        argv.append("--head")
    if content_type:
        argv += ["--header", f"Content-Type: {content_type}"]
    if method == "POST":
        argv += ["--data-binary", "@-"]
    argv.append(TARGET + check_path(path))
    return argv


def parse_status(stderr: bytes) -> tuple[int, str]:
    """Status and content type from curl's write-out (the last line of stderr)."""
    lines = stderr.decode("utf-8", "replace").strip().splitlines()
    match = STATUS_LINE.match(lines[-1]) if lines else None
    if match is None or match.group(1) == "000":
        raise BridgeError(HTTPStatus.BAD_GATEWAY, "Ollama on the Windows host did not answer")
    return int(match.group(1)), match.group(2).strip()


RETRY_SAFE_POSTS = frozenset({"/api/chat", "/api/generate", "/api/show", "/v1/chat/completions"})


def retry_safe(method: str, path: str) -> bool:
    """Requests with no side effect on the host, which may be sent twice."""
    bare = path.split("?", 1)[0]
    return method in {"GET", "HEAD"} or (method == "POST" and bare in RETRY_SAFE_POSTS)


def no_answer(done: subprocess.CompletedProcess[bytes]) -> bool:
    """curl ended without an HTTP status: Ollama sent no reply."""
    lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
    match = STATUS_LINE.match(lines[-1]) if lines else None
    return match is None or match.group(1) == "000"


def curl_error(stderr: bytes) -> str:
    """curl's own message, without the status line; it holds no request data."""
    lines = stderr.decode("utf-8", "replace").strip().splitlines()
    return " ".join(lines[:-1])[:200] or "no message"


class Forwarder:
    """Runs Windows curl for one request. The curl path is injected for tests."""

    def __init__(
        self,
        curl: str = WINDOWS_CURL,
        timeout: float = TIMEOUT_SECONDS + 5,
        retries: int = CONNECT_RETRIES,
        pause: float = RETRY_PAUSE_SECONDS,
    ) -> None:
        self._curl = curl
        self._timeout = timeout
        self._retries = retries
        self._pause = pause

    def forward(self, method: str, path: str, content_type: str | None, body: bytes) -> Reply:
        if method not in METHODS:
            raise BridgeError(HTTPStatus.METHOD_NOT_ALLOWED, "method not forwarded")
        check_path(path)
        check_endpoint(method, path)
        check_body(body)
        argv = curl_argv(self._curl, method, path, content_type)
        for attempt in range(self._retries + 1):
            try:
                done = subprocess.run(
                    argv, input=body, capture_output=True, timeout=self._timeout, check=False
                )
            except subprocess.TimeoutExpired:
                raise BridgeError(HTTPStatus.BAD_GATEWAY, "Windows curl timed out") from None
            except OSError as error:
                # Interop can fail to start a Windows process; nothing was sent.
                log.warning("could not run Windows curl (%s), attempt %d", error, attempt + 1)
                if attempt < self._retries:
                    time.sleep(min(self._pause * 2**attempt, RETRY_PAUSE_CAP))
                    continue
                raise BridgeError(HTTPStatus.BAD_GATEWAY, "could not run Windows curl") from None
            if done.returncode != 0:
                log.warning(
                    "Windows curl exited with %d, attempt %d: %s",
                    done.returncode,
                    attempt + 1,
                    curl_error(done.stderr),
                )
            if (
                attempt < self._retries
                and no_answer(done)
                and (done.returncode == CURL_COULDNT_CONNECT or retry_safe(method, path))
            ):
                # No reply came back. A refused connection never reached Ollama;
                # a read or a chat request has no side effect, so sending it
                # again at worst repeats a generation.
                time.sleep(min(self._pause * 2**attempt, RETRY_PAUSE_CAP))
                continue
            status, content_type_out = parse_status(done.stderr)
            return Reply(status, content_type_out or "application/octet-stream", done.stdout)
        raise AssertionError("unreachable")  # pragma: no cover


def make_handler(forwarder: Forwarder) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "ollama-bridge"

        def do_GET(self) -> None:
            self._relay("GET")

        def do_POST(self) -> None:
            self._relay("POST")

        def do_DELETE(self) -> None:
            self._relay("DELETE")

        def do_HEAD(self) -> None:
            self._relay("HEAD")

        def do_PUT(self) -> None:
            self._relay("PUT")

        def _relay(self, method: str) -> None:
            started = time.monotonic()
            try:
                body = self._body()
                check_origin(self.headers.get("Host"), self.headers.get("Origin"))
                reply = forwarder.forward(method, self.path, self.headers.get("Content-Type"), body)
            except BridgeError as exc:
                reply = Reply(exc.status, "application/json", _error_body(str(exc)))
            self._send(reply, method)
            elapsed = time.monotonic() - started
            log.info("%s %s %d %.3fs", method, self.path.split("?")[0], reply.status, elapsed)

        def _body(self) -> bytes:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                raise BridgeError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "request body too large")
            return self.rfile.read(length) if length else b""

        def _send(self, reply: Reply, method: str) -> None:
            self.send_response(reply.status)
            self.send_header("Content-Type", reply.content_type)
            self.send_header("Content-Length", str(len(reply.body)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(reply.body)

        def log_message(self, format: str, *args: object) -> None:
            """Silence the default access log: it would print the query string."""

    return Handler


def _error_body(message: str) -> bytes:
    return json.dumps({"error": message}).encode("utf-8")


def serve(port: int, forwarder: Forwarder) -> ThreadingHTTPServer:
    """A server bound to 127.0.0.1 only; the caller runs ``serve_forever``."""
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(forwarder))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ollama_bridge", description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--curl", default=WINDOWS_CURL, help="path of Windows curl.exe")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    server = serve(args.port, Forwarder(args.curl))
    print(f"ollama bridge on http://127.0.0.1:{args.port} -> Windows {TARGET}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
