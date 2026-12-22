"""Keeps the console's one event stream to the gateway open.

Responsibility: connect, check the gateway's ``hello``, publish its events to
the hub, and reconnect with exponential backoff and jitter. A rejected token
and a different schema version end the attempts, because retrying cannot fix
them. Each change of the link's state is published to the tabs as a ``link``
event and logged once with the command that fixes it. Events that do not fit the
contract are left out, and tabs learn how many. It must not log text received
from the gateway.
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
from provgate_console.shapes import JsonObject
from provgate_console.sse import SseReader, frame

HELLO_SECONDS = 10.0
MAX_VERSION_CHARS = 64
# A flood of bad events must not push good ones out of the tabs' buffers.
DROPPED_NOTICE_SECONDS = 1.0
logger = logging.getLogger("provgate_console")


class VersionMismatchError(Exception):
    """The gateway speaks another version of the event schema."""

    def __init__(self, gateway_version: str | None) -> None:
        super().__init__("the gateway speaks another event version")
        self.gateway_version = gateway_version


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
        self._url = url
        self._dropped = 0
        self._warned = False
        self._notice: asyncio.TimerHandle | None = None
        self._noticed = 0
        self._task: asyncio.Task[None] | None = None
        self._status = (
            self._needs_person("token_missing", fixes.new_token)
            if client is None
            else LinkStatus("connecting", url, f"Connecting to the gateway at {url}.")
        )

    def status_json(self) -> JsonObject:
        return self._shown().to_json(self._dropped)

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
        if self._notice is not None:
            self._notice.cancel()
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait([self._task])

    def token_rejected(self) -> None:
        """The gateway refused the token on another request: stop here too."""
        if self._task is not None:
            self._task.cancel()
        self._change(self._needs_person("token_rejected", self._fixes.new_token))

    async def _run(self, client: GatewayClient) -> None:
        failures = 0
        while True:
            started = time.monotonic()
            try:
                await self._follow(client)
            except TokenRejectedError:
                self._change(self._needs_person("token_rejected", self._fixes.new_token))
                return
            except VersionMismatchError as error:
                status = self._needs_person("version_mismatch", self._fixes.same_version)
                self._change(replace(status, gateway_version=error.gateway_version))
                return
            except GatewayUnreachableError:
                status = self._no_answer()
            except (GatewayAnswerError, TimeoutError):
                status = self._wrong_answer()
            except Exception as error:  # a defect must lead to a retry, not to a dead link
                logger.warning("The gateway stream failed (%s).", type(error).__name__)
                status = self._wrong_answer()
            if time.monotonic() - started >= self._backoff.stable_seconds:
                failures = 0
            delay = self._backoff.delay(failures)
            failures += 1
            self._change(replace(status, retry_in_s=round(delay, 2)))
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
                self._dropped += 1
                self._tell_dropped()
                self._warn_once()
            return
        event = parse_object(data)
        if event.get("type") != "hello":
            raise GatewayAnswerError("the gateway did not start with hello")
        version = event.get("schema_version")
        if isinstance(version, bool) or version != EVENTS_SCHEMA_VERSION:
            raise VersionMismatchError(self._shown_version(client, event))
        self._connected(self._accept(client, event), event)

    def _shown_version(self, client: GatewayClient, hello: JsonObject) -> str | None:
        """From a ``hello`` that was not checked: any text, or none, may be in it."""
        version = hello.get("gateway_version")
        if not isinstance(version, str) or client.leaks_token(version):
            return None
        return version[:MAX_VERSION_CHARS]

    def _accept(self, client: GatewayClient, event: JsonObject) -> bytes:
        check_event(event)
        if client.leaks_token(dump(event)):
            raise GatewayAnswerError("the gateway sent an event the console does not pass on")
        return frame(event)

    def _connected(self, hello: bytes, event: JsonObject) -> None:
        version, mode = str(event["gateway_version"]), str(event["mode"])
        message = f"Connected to the gateway at {self._url}."
        shown = version[:MAX_VERSION_CHARS]
        self._change(LinkStatus("connected", self._url, message, gateway_version=shown, mode=mode))
        self._hello = hello
        self._hub.publish(hello)

    def _warn_once(self) -> None:
        if not self._warned:
            self._warned = True
            logger.warning("Dropped a gateway event that is outside the contract.")
            _log_steps(self._shown())

    def _tell_dropped(self) -> None:
        """Send the tabs the new count: at once, then at most once in each interval,
        the last count included."""
        if self._notice is None and self._noticed != self._dropped:
            self._noticed = self._dropped
            self._hub.publish(self._link_frame())
            loop = asyncio.get_running_loop()
            self._notice = loop.call_later(DROPPED_NOTICE_SECONDS, self._after_notice)

    def _after_notice(self) -> None:
        self._notice = None
        self._tell_dropped()

    def _change(self, status: LinkStatus) -> None:
        before = self._status
        self._hello = None
        self._status = status
        self._hub.publish(self._link_frame())
        if (status.state, status.message) != (before.state, before.message):
            _log_link(status)

    def _link_frame(self) -> bytes:
        return frame({"type": "link", "ts": time.time(), "gateway": self.status_json()})

    def _shown(self) -> LinkStatus:
        """The status, with what to do about events that were left out."""
        if self._status.state != "connected" or self._dropped == 0:
            return self._status
        message = (
            f"{self._status.message} Messages from it that the console cannot read "
            f"and does not show: {self._dropped}."
        )
        step = _steps(_LOOK_FOR_WAITING % self._fixes.listing, self._fixes.fill_in)
        fix = self._fixes.list_waiting
        return replace(self._status, message=message, next_step=step, fix=fix)

    # ---- what each state says -----------------------------------------------------

    def _no_answer(self) -> LinkStatus:
        message = f"The gateway at {self._url} does not answer; the console keeps trying."
        step = _steps("Start the gateway.", self._fixes.fill_in)
        return LinkStatus("unreachable", self._url, message, step, self._fixes.start_gateway)

    def _wrong_answer(self) -> LinkStatus:
        message = (
            f"Something answers at {self._url}, but not as a gateway does; "
            "the console keeps trying."
        )
        step = (
            "Check that --gateway names the gateway's port and that no other program listens there."
        )
        return LinkStatus("unreachable", self._url, message, step)

    def _needs_person(self, state: LinkState, fix: str) -> LinkStatus:
        """A state that trying again cannot change."""
        message, step = _FOR_A_PERSON[state]
        step = _steps(step, self._fixes.fill_in)
        return LinkStatus(state, self._url, message % self._url, step, fix)


_NEW_ADDRESS = (
    "It then has a new address: tabs of the old one stop working, "
    "so open the new link it prints in its terminal."
)
_FOR_A_PERSON: dict[LinkState, tuple[str, str]] = {
    "token_missing": (
        "There is no operator token for the gateway at %s, so live is off.",
        "Stop this console and start it with a new token. " + _NEW_ADDRESS,
    ),
    "token_rejected": (
        "The gateway at %s refused the operator token; the console stopped trying.",
        "Stop this console and start it with a new token. " + _NEW_ADDRESS,
    ),
    "version_mismatch": (
        "The gateway at %s speaks another event version; the console stopped trying.",
        "Stop the gateway, start it from this version, then restart this console. " + _NEW_ADDRESS,
    ),
}


_LOOK_FOR_WAITING = (
    "A request that waits for approval may be among them. List all waiting requests with "
    "`%s`, which reads the operator token from PROVGATE_TOKEN."
)


def _steps(*sentences: str | None) -> str:
    return " ".join(sentence for sentence in sentences if sentence)


def _log_link(status: LinkStatus) -> None:
    logger.info(status.message)
    _log_steps(status)


def _log_steps(status: LinkStatus) -> None:
    if status.next_step is not None:
        logger.info(status.next_step)
    if status.fix is not None:
        logger.info("  %s", status.fix)
