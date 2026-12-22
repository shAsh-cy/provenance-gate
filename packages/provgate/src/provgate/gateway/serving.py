"""The gateway's HTTP server and how a gateway process stops.

Responsibility: open the listening socket before anything else is built, so a
port that cannot be used is a typed error; keep the error that stops the app
from starting instead of printing its traceback; and own SIGINT and SIGTERM
while the gateway runs, so that the process ends only after the audit log is
closed, or says that it could not be written. A stopping server ends its
``/events`` streams, waits ``GRACE_SECONDS`` for calls in progress, then answers
those with ``PG_OUTCOME_UNKNOWN``. It must not know routes, tokens or policy.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from types import FrameType, TracebackType

import anyio
import uvicorn
from mcp_relay.interceptor import CallNext
from mcp_relay.types import ToolCall, ToolDef, ToolResult
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from provgate import wire
from provgate.cli.services import PortUnavailableError
from provgate.errors import ErrorCode
from provgate.gateway.app import Gateway
from provgate.gateway.denials import MESSAGES

GRACE_SECONDS = 5
LOG_FAILED = 1
"""The exit status when the audit log could not be written, whatever ended the process."""
ANSWER_SECONDS = 1
"""How long the answers to the calls cut off after ``GRACE_SECONDS`` may take to send."""

_log = logging.getLogger("uvicorn.error")


def listen(host: str, port: int) -> socket.socket:
    """A listening socket on ``host:port``. Raises PortUnavailableError."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        return socket.create_server((host, port), family=family)
    except (OSError, OverflowError) as exc:
        reason = exc.errno if isinstance(exc, OSError) else None
        raise PortUnavailableError(host, port, reason) from exc


# ---- signals ---------------------------------------------------------------------


class StopSignals:
    """SIGINT and SIGTERM for the block: the process ends only after ``close_audit``.

    One signal asks the listeners to stop. SIGINT after that ends the process at
    once, still after ``close_audit``, which then runs on its own thread because
    the interrupted main thread may hold the audit log's lock. Leaving the block
    after SIGTERM ends the process with that signal, as a supervisor expects;
    after SIGINT it returns. An error that leaves the block goes on instead, so
    a log that cannot be written is not hidden behind the signal. Where the
    process ends without leaving the block, ``report`` prints that error and the
    status is ``LOG_FAILED``. Outside the main thread it handles nothing.
    """

    def __init__(
        self, close_audit: Callable[[], None], report: Callable[[Exception], None]
    ) -> None:
        self._close_audit = close_audit
        self._report = report
        self._listeners: list[Callable[[], None]] = []
        self._previous: dict[int, signal.Handlers | int | Callable[..., object] | None] = {}
        self._received: int | None = None

    def __enter__(self) -> StopSignals:
        if threading.current_thread() is threading.main_thread():
            for number in (signal.SIGINT, signal.SIGTERM):
                self._previous[number] = signal.signal(number, self._handle)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        for number, handler in self._previous.items():
            signal.signal(number, handler)
        if exc is None and self._received == signal.SIGTERM:
            signal.raise_signal(signal.SIGTERM)

    def _handle(self, number: int, _: FrameType | None) -> None:
        if self._received is None:
            self._received = number
            for listener in list(self._listeners):
                listener()
        elif number == signal.SIGINT:
            threading.Thread(target=self._end_now, name="provgate-stop").start()

    def _end_now(self) -> None:
        try:
            self._close_or_fail()
        finally:
            os._exit(128 + signal.SIGINT)

    def _close_or_fail(self) -> None:
        try:
            self._close_audit()
        except Exception as exc:
            try:
                self._report(exc)
            finally:
                os._exit(LOG_FAILED)

    @contextmanager
    def telling(self, listener: Callable[[], None]) -> Iterator[None]:
        """Call ``listener`` when a signal arrives in the block, or now if one has."""
        self._listeners.append(listener)
        if self._received is not None:
            listener()
        try:
            yield
        finally:
            self._listeners.remove(listener)

    async def wait(self) -> None:
        loop, stopped = asyncio.get_running_loop(), asyncio.Event()

        def wake() -> None:
            loop.call_soon_threadsafe(stopped.set)

        with self.telling(wake):
            await stopped.wait()

    def end_process(self) -> None:
        """Close the audit log, then end the process with the signal it received, without
        waiting for its threads."""
        self._close_or_fail()
        if self._received is not None:
            signal.signal(self._received, signal.SIG_DFL)
            signal.raise_signal(self._received)


# ---- calls in progress -------------------------------------------------------------


class CallCutoff:
    """An interceptor that can end the calls still waiting for their server.

    Such a call was forwarded, so its server may have acted on it: the answer
    is ``PG_OUTCOME_UNKNOWN``. Place it behind the policy stage, which adds the
    ids of the decision, and before the labelling stage, which removes our own
    keys from what a server sends. Bound: one scope per call in progress.
    """

    __slots__ = ("_scopes",)

    def __init__(self) -> None:
        self._scopes: set[anyio.CancelScope] = set()

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return list(tools)

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        with anyio.CancelScope() as scope:
            self._scopes.add(scope)
            try:
                return await call_next(call)
            finally:
                self._scopes.discard(scope)
        code = ErrorCode.OUTCOME_UNKNOWN
        return ToolResult.error(code.value, MESSAGES[code], {wire.ERROR_CODE: code.value})

    def cut(self) -> None:
        for scope in list(self._scopes):
            scope.cancel()


# ---- the server ----------------------------------------------------------------------


class _Startup:
    """The app, except that what stops it from starting is kept, not printed, and that
    ``give_up`` ends the wait for servers that do not answer."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self._scope: anyio.CancelScope | None = None
        self._given_up = False
        self._started = False
        self.error: BaseException | None = None

    def give_up(self) -> None:
        """Cancel the start. Nothing happens once the app has started."""
        self._given_up = not self._started
        if self._given_up and self._scope is not None:
            self._scope.cancel()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "lifespan":
            await self._app(scope, receive, send)
            return

        async def report(message: Message) -> None:
            self._started = self._started or message["type"] == "lifespan.startup.complete"
            failed = message["type"] == "lifespan.startup.failed"
            await send({"type": message["type"]} if failed else message)

        try:
            with anyio.CancelScope() as self._scope:
                if self._given_up:
                    self._scope.cancel()
                await self._app(scope, receive, report)
        except BaseException as exc:
            if not self._started:
                self.error = exc
            raise
        if self._scope.cancelled_caught:
            await send({"type": "lifespan.startup.failed"})


def _is_news(record: logging.LogRecord) -> bool:
    """False for what the gateway reports itself: a failed start, and requests that
    were cancelled because it stops."""
    cancelled = record.exc_info and isinstance(record.exc_info[1], asyncio.CancelledError)
    return not cancelled and record.msg != "Application startup failed. Exiting."


class GatewayServer(uvicorn.Server):
    """A uvicorn server that stops as ``stop`` says and ends its event streams then."""

    def __init__(
        self,
        gateway: Gateway,
        app: ASGIApp,
        config: Callable[[ASGIApp], uvicorn.Config],
        stop: StopSignals,
        cutoff: CallCutoff | None = None,
    ) -> None:
        self._app = _Startup(app)
        settings = config(self._app)
        settings.timeout_graceful_shutdown = GRACE_SECONDS + ANSWER_SECONDS
        super().__init__(settings)
        self._gateway = gateway
        self._stop = stop
        self._cutoff = cutoff or CallCutoff()
        _log.addFilter(_is_news)

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        loop = asyncio.get_running_loop()

        def ask_to_exit() -> None:
            self.should_exit = True
            loop.call_soon_threadsafe(self._app.give_up)

        with self._stop.telling(ask_to_exit):
            yield

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        """Raises what stopped the app from starting, where uvicorn exits with a code.
        After a signal it returns without having started, and uvicorn ends."""
        try:
            await super().startup(sockets)
        except SystemExit:
            if self._app.error is None and not self.should_exit:
                raise
        if self._app.error is not None:
            raise self._app.error
        if not self.started:
            return
        for sock in sockets or []:
            host, port = sock.getsockname()[:2]
            shown = f"[{host}]" if ":" in host else host
            _log.info("Uvicorn running on http://%s:%d (Press CTRL+C to quit)", shown, port)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._gateway.close()
        timer = asyncio.get_running_loop().call_later(GRACE_SECONDS, self._cutoff.cut)
        try:
            await super().shutdown(sockets)
        finally:
            timer.cancel()
