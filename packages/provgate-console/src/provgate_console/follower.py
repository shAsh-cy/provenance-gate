"""Keeps the console's one event stream to the gateway open.

Responsibility: connect, check the gateway's ``hello``, publish its events to
the hub, and reconnect with exponential backoff and jitter. A rejected token
and a different schema version end the attempts, because retrying cannot fix
them. Each change of the link's state is published to the tabs as a ``link``
event and logged once with the command that fixes it. It must not log text
received from the gateway.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from provgate_console.contract import (
    EVENTS_SCHEMA_VERSION,
    JsonObject,
    check_event,
    dump,
    parse_object,
)
from provgate_console.errors import (
    GatewayAnswerError,
    GatewayUnreachableError,
    TokenRejectedError,
)
from provgate_console.gateway import GatewayClient
from provgate_console.hub import Hub
from provgate_console.link import Fixes, LinkState, LinkStatus
from provgate_console.sse import SseReader, frame

HELLO_SECONDS = 10.0
MAX_VERSION_CHARS = 64
logger = logging.getLogger("provgate_console")


class VersionMismatchError(Exception):
    """The gateway speaks another version of the event schema."""


@dataclass(frozen=True, slots=True)
class Backoff:
    """Delays that double from ``base`` to ``ceiling``, each cut by up to half at random."""

    base: float = 0.5
    ceiling: float = 30.0
    # A connection that lasted this long starts the delays again from ``base``.
    stable_seconds: float = 5.0
    jitter: Callable[[], float] = random.random

    def delay(self, failures: int) -> float:
        full = min(self.ceiling, self.base * 2.0 ** min(failures, 16))
        return full * (1.0 - self.jitter() / 2.0)


class Follower:
    def __init__(
        self,
        *,
        client: GatewayClient | None,
        hub: Hub,
        url: str,
        fixes: Fixes,
        backoff: Backoff | None = None,
        hello_seconds: float = HELLO_SECONDS,
    ) -> None:
        self._client = client
        self._hub = hub
        self._fixes = fixes
        self._backoff = backoff or Backoff()
        self._hello_seconds = hello_seconds
        self._hello: bytes | None = None
        self._warned = False
        self._task: asyncio.Task[None] | None = None
        self._status = (
            LinkStatus("connecting", url)
            if client is not None
            else LinkStatus("token_missing", url, fix=fixes.new_token)
        )

    @property
    def status(self) -> LinkStatus:
        return self._status

    def greeting(self) -> list[bytes]:
        """What a new tab needs before the events that follow."""
        frames = [self._link_frame()]
        if self._hello is not None:
            frames.append(self._hello)
        return frames

    def start(self) -> None:
        if self._client is None:
            _log_link(self._status)
            return
        self._task = asyncio.create_task(self._run(self._client))

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait([self._task])

    def token_rejected(self) -> None:
        """The gateway refused the token on another request: stop here too."""
        if self._task is not None:
            self._task.cancel()
        self._change("token_rejected", fix=self._fixes.new_token)

    async def _run(self, client: GatewayClient) -> None:
        failures = 0
        while True:
            started = time.monotonic()
            fix = None
            try:
                await self._follow(client)
            except TokenRejectedError:
                self._change("token_rejected", fix=self._fixes.new_token)
                return
            except VersionMismatchError:
                self._change("version_mismatch", fix=self._fixes.same_version)
                return
            except GatewayUnreachableError:
                fix = self._fixes.start_gateway
            except Exception as error:  # any answer must lead to a retry, not to a dead link
                logger.warning("the gateway stream failed (%s)", type(error).__name__)
            if time.monotonic() - started >= self._backoff.stable_seconds:
                failures = 0
            delay = self._backoff.delay(failures)
            failures += 1
            self._change("unreachable", retry_in_s=round(delay, 2), fix=fix)
            await asyncio.sleep(delay)

    async def _follow(self, client: GatewayClient) -> None:
        """One connection, from ``hello`` to its end, which is always an error."""
        self._warned = False
        reader = SseReader()
        async with asyncio.timeout(self._hello_seconds) as deadline, client.events() as chunks:
            async for chunk in chunks:
                for data in reader.feed(chunk):
                    self._receive(client, data)
                    deadline.reschedule(None)
        raise GatewayUnreachableError("the gateway ended the stream")

    def _receive(self, client: GatewayClient, data: bytes) -> None:
        if self._status.state == "connected":
            try:
                self._hub.publish(self._accept(client, parse_object(data)))
            except GatewayAnswerError:
                self._warn_once()
            return
        event = parse_object(data)
        if event.get("type") != "hello":
            raise GatewayAnswerError("the gateway did not start with hello")
        version = event.get("schema_version")
        if isinstance(version, bool) or version != EVENTS_SCHEMA_VERSION:
            raise VersionMismatchError
        self._connected(self._accept(client, event), event)

    def _accept(self, client: GatewayClient, event: JsonObject) -> bytes:
        check_event(event)
        if client.leaks_token(dump(event)):
            raise GatewayAnswerError("the gateway sent an event the console does not pass on")
        return frame(event)

    def _connected(self, hello: bytes, event: JsonObject) -> None:
        version, mode = str(event["gateway_version"]), str(event["mode"])
        self._change("connected", gateway_version=version[:MAX_VERSION_CHARS], mode=mode)
        self._hello = hello
        self._hub.publish(hello)

    def _warn_once(self) -> None:
        if not self._warned:
            self._warned = True
            logger.warning("dropped a gateway event that is outside the contract")

    def _change(
        self,
        state: LinkState,
        *,
        gateway_version: str | None = None,
        mode: str | None = None,
        retry_in_s: float | None = None,
        fix: str | None = None,
    ) -> None:
        before = self._status.state
        self._hello = None
        self._status = replace(
            self._status,
            state=state,
            gateway_version=gateway_version,
            mode=mode,
            retry_in_s=retry_in_s,
            fix=fix,
        )
        self._hub.publish(self._link_frame())
        if state != before:
            _log_link(self._status)

    def _link_frame(self) -> bytes:
        return frame({"type": "link", "ts": time.time(), "gateway": self._status.to_json()})


_SENTENCES: dict[LinkState, str] = {
    "connecting": "Connecting to the gateway at %s.",
    "connected": "Connected to the gateway at %s.",
    "unreachable": "The gateway at %s does not answer; the console keeps trying.",
    "token_rejected": "The gateway at %s refused the operator token; no more attempts.",
    "token_missing": "There is no operator token for the gateway at %s, so live is off.",
    "version_mismatch": "The gateway at %s speaks another event version; no more attempts.",
}
_STEPS: dict[LinkState, str] = {
    "unreachable": "Start it with: %s",
    "token_rejected": "Stop this console, then run: %s",
    "token_missing": "Stop this console, then run: %s",
    "version_mismatch": "Stop the gateway, run this, then restart this console: %s",
}


def _log_link(status: LinkStatus) -> None:
    logger.info(_SENTENCES[status.state], status.url)
    if status.fix is not None:
        logger.info(_STEPS[status.state], status.fix)
