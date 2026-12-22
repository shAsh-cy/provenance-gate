"""Runs the console on one socket.

Responsibility: bind the socket before anything is printed, run uvicorn on it,
announce the console once it accepts connections, and end the tabs' streams
when a shutdown starts. It must not log requests: the login code is in a URL.
"""

from __future__ import annotations

import errno
import socket
from collections.abc import Callable

import uvicorn

from provgate_console.app import Console
from provgate_console.errors import ConsoleError

# A tab that stopped reading cannot finish its response; it is cut after this.
SHUTDOWN_SECONDS = 2
MAX_CONNECTIONS = 128


def bind(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
        # Listening here makes a second console on the port fail now, not later.
        sock.listen(128)
    except OSError as error:
        sock.close()
        if error.errno == errno.EADDRINUSE:
            sentence = f"Port {port} on {host} is already in use."
        else:
            sentence = f"The console cannot listen on port {port} of {host}."
        raise ConsoleError(
            sentence, "Stop the program that uses it, or pass another port with --port."
        ) from None
    return sock


class ConsoleServer(uvicorn.Server):
    def __init__(self, console: Console, announce: Callable[[], None]) -> None:
        super().__init__(
            uvicorn.Config(
                console.asgi(),
                http="h11",
                ws="none",
                lifespan="on",
                log_config=None,
                access_log=False,
                proxy_headers=False,
                server_header=False,
                limit_concurrency=MAX_CONNECTIONS,
                timeout_graceful_shutdown=SHUTDOWN_SECONDS,
            )
        )
        self._console = console
        self._announce = announce

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self._announce()

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._console.end_streams()
        await super().shutdown(sockets=sockets)
