"""One SDK client connection and the task that owns it.

Responsibility: run the task that opens an SDK ``Client``, holds it open and
closes it. The SDK's transports keep task groups, and an error in one of them
cancels the task that entered it. Here that task is never the caller's: a
server that dies ends its own connection and nothing else, in particular not
the gateway's lifespan or a request that happened to open the connection. A
connection that lost its server is retired: it takes no new call, and closes
when the calls on it have ended. It must not decide when to connect again and
must not know how a transport reaches its server.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AsyncExitStack, contextmanager
from contextvars import Context

from mcp import Client

logger = logging.getLogger(__name__)

type Opener = Callable[[AsyncExitStack, Connection], Awaitable[Client]]
"""Builds and enters the client on the stack; returns it connected."""


def leaf_error(exc: Exception) -> Exception:
    """The error inside a task group's exception group, or ``exc`` itself."""
    while isinstance(exc, ExceptionGroup):
        exc = exc.exceptions[0]
    return exc


class Connection:
    """Starts opening at once. Wait for ``opened``, then read ``error`` or ``client``."""

    __slots__ = (
        "_calls",
        "_expired",
        "_on_end",
        "_retired",
        "_stop",
        "client",
        "epoch",
        "error",
        "opened",
        "task",
    )

    def __init__(
        self,
        epoch: int,
        opener: Opener,
        open_seconds: float,
        on_end: Callable[[Connection], None],
    ) -> None:
        self.epoch = epoch
        self.client: Client | None = None
        self.error: Exception | None = None
        """Why the connection could not be opened."""
        self.opened = asyncio.Event()
        self._stop = asyncio.Event()
        self._retired = False
        self._expired = False
        self._calls = 0
        self._on_end = on_end
        # An empty context: the task outlives the request that asked for it.
        self.task = asyncio.create_task(self._run(opener, open_seconds), context=Context())

    @property
    def usable(self) -> bool:
        return self.client is not None and not self._retired

    @property
    def opening(self) -> bool:
        return not self.opened.is_set()

    @contextmanager
    def use(self) -> Iterator[None]:
        """Count a call, so a retired connection stays open until it has ended."""
        self._calls += 1
        try:
            yield
        finally:
            self._calls -= 1
            if self._retired and self._calls == 0:
                self._stop.set()

    def retire(self) -> None:
        """Take no new call; close once the calls in progress have ended."""
        self._retired = True
        if self._calls == 0:
            self._stop.set()

    def close(self) -> None:
        """Close now. Calls in progress fail."""
        self._retired = True
        self._stop.set()
        if self.opening:
            self.task.cancel()

    async def _run(self, opener: Opener, open_seconds: float) -> None:
        expiry = asyncio.get_running_loop().call_later(open_seconds, self._expire)
        try:
            async with AsyncExitStack() as stack:
                client = await opener(stack, self)
                expiry.cancel()
                self.client = client
                self.opened.set()
                await self._stop.wait()
        except Exception as exc:
            self._failed(leaf_error(exc))
        except asyncio.CancelledError:
            if not self._expired:
                self.error = self.error or ConnectionAbortedError()
                raise
            self._failed(TimeoutError())
        finally:
            expiry.cancel()
            self.client = None
            self.opened.set()
            self._on_end(self)

    def _expire(self) -> None:
        self._expired = True
        self.task.cancel()

    def _failed(self, exc: Exception) -> None:
        if self.opening:
            self.error = exc
        elif logger.isEnabledFor(logging.DEBUG):
            logger.debug("a connection ended with %s", type(exc).__name__)
