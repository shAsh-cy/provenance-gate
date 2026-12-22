"""Runs the console on its loopback sockets.

Responsibility: bind the sockets before anything is printed, run uvicorn on it,
announce the console once it accepts connections, close connections that do not
finish a request, and end within seconds of a shutdown whatever the tabs do.
It must not log requests: the login code is in a URL.
"""

from __future__ import annotations

import asyncio
import errno
import socket
from collections.abc import Callable
from typing import cast

import uvicorn
from starlette.types import Receive, Scope, Send
from uvicorn.protocols.http.h11_impl import H11Protocol

from provgate_console.app import Console
from provgate_console.errors import ConsoleError

# A tab that stopped reading cannot finish its response; it is cut after this.
SHUTDOWN_SECONDS = 2.0
# Only reached if cutting the connections did not end the requests.
_LAST_RESORT_SECONDS = 5
REQUEST_SECONDS = 10.0
# Requests are refused with 503 above this, and connections closed above twice this.
MAX_CONNECTIONS = 128
_PORT_ATTEMPTS = 20
_NO_IPV6 = (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL)
_OTHER = "Stop the program that uses it, or pass another port with --port."


def bind(port: int, *, both: bool = True) -> list[socket.socket]:
    """Listen on 127.0.0.1 and, with ``both``, on ::1 at the same port. Browsers take a
    ``localhost`` name to either one, ::1 before 127.0.0.1: a program that held the port
    on ::1 alone would be sent the login link."""
    # With port 0, the port the system picks on 127.0.0.1 may be taken on ::1.
    for _ in range(_PORT_ATTEMPTS if port == 0 else 1):
        try:
            return _bind_once(port, both)
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise ConsoleError(f"The console cannot listen on port {port}.", _OTHER) from None
    raise ConsoleError(f"Port {port} is already in use on 127.0.0.1 or ::1.", _OTHER)


def _bind_once(port: int, both: bool) -> list[socket.socket]:
    ipv4 = _listen(socket.AF_INET, "127.0.0.1", port)
    if not both:
        return [ipv4]
    try:
        return [ipv4, _listen(socket.AF_INET6, "::1", ipv4.getsockname()[1])]
    except OSError as error:
        if error.errno in _NO_IPV6:  # then no other program can listen there either
            return [ipv4]
        ipv4.close()
        raise


def _listen(family: socket.AddressFamily, host: str, port: int) -> socket.socket:
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        # Listening here makes a second console on the port fail now, not later.
        sock.listen(128)
    except OSError:
        sock.close()
        raise
    return sock


class BoundedProtocol(H11Protocol):
    """uvicorn's HTTP protocol, closing a connection on which no whole request
    arrives in time. Sending a byte now and then does not extend the time."""

    request_seconds = REQUEST_SECONDS
    _deadline: asyncio.TimerHandle | None = None

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        super().connection_made(transport)
        if len(self.connections) > 2 * MAX_CONNECTIONS:
            transport.abort()
        self._watch()

    def connection_lost(self, exc: Exception | None) -> None:
        super().connection_lost(exc)
        self._stop_watch()

    def data_received(self, data: bytes) -> None:
        super().data_received(data)
        self._watch()

    def on_response_complete(self) -> None:
        super().on_response_complete()
        self._watch()

    def _watch(self) -> None:
        """Run the clock whenever no request is being answered."""
        if self.cycle is not None and not self.cycle.response_complete:
            self._stop_watch()
        elif self._deadline is None and not self.transport.is_closing():
            self._deadline = self.loop.call_later(self.request_seconds, self.transport.abort)

    def _stop_watch(self) -> None:
        if self._deadline is not None:
            self._deadline.cancel()
            self._deadline = None


class ConsoleServer(uvicorn.Server):
    def __init__(self, console: Console, announce: Callable[[], None]) -> None:
        self._console = console
        self._announce = announce
        self._app = console.asgi(self._busy)
        super().__init__(
            uvicorn.Config(
                self._run_app,
                interface="asgi3",
                http=BoundedProtocol,
                ws="none",
                lifespan="on",
                log_config=None,
                access_log=False,
                proxy_headers=False,
                server_header=False,
                timeout_graceful_shutdown=_LAST_RESORT_SECONDS,
            )
        )

    def _busy(self) -> bool:
        return len(self.server_state.connections) > MAX_CONNECTIONS

    async def _run_app(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await self._app(scope, receive, send)
        except asyncio.CancelledError:
            # _cut ended this request on purpose; there is no one left to answer.
            if not self.should_exit:
                raise

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self._announce()

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._console.end_streams()
        cut = asyncio.get_running_loop().call_later(SHUTDOWN_SECONDS, self._cut)
        try:
            await super().shutdown(sockets=sockets)
        finally:
            cut.cancel()

    def _cut(self) -> None:
        for connection in list(self.server_state.connections):
            cast(BoundedProtocol, connection).transport.abort()
        for task in list(self.server_state.tasks):
            task.cancel()
