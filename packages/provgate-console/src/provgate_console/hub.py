"""Fans the one gateway stream out to browser tabs.

Responsibility: a bounded number of tabs, each with a buffer bounded in events
and in bytes. When a buffer is full its oldest event is dropped and counted in
``Tab.dropped``; the browser sees the loss as a gap in ``seq``. Publishing
never waits, so a slow tab delays no other. It must not look into events.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable
from enum import Enum

MAX_TABS = 16
MAX_TAB_EVENTS = 256
MAX_TAB_BYTES = 8 * 1024 * 1024


class Closed(Enum):
    CLOSED = "closed"


CLOSED = Closed.CLOSED


class TooManyTabsError(Exception):
    """The bound on open tabs is reached."""


class Tab:
    __slots__ = (
        "_bytes",
        "_closed",
        "_frames",
        "_max_bytes",
        "_max_events",
        "_wake",
        "dropped",
        "owner",
    )

    def __init__(self, max_events: int, max_bytes: int, owner: object) -> None:
        self.owner = owner
        self._frames: deque[bytes] = deque()
        self._bytes = 0
        self._max_events = max_events
        self._max_bytes = max_bytes
        self._wake = asyncio.Event()
        self._closed = False
        self.dropped = 0

    def push(self, frame: bytes) -> None:
        self._frames.append(frame)
        self._bytes += len(frame)
        while len(self._frames) > self._max_events or (
            self._bytes > self._max_bytes and len(self._frames) > 1
        ):
            self._bytes -= len(self._frames.popleft())
            self.dropped += 1
        self._wake.set()

    def close(self) -> None:
        self._closed = True
        self._wake.set()

    async def next(self, timeout: float) -> bytes | Closed | None:
        """The next frame, None after ``timeout`` quiet seconds, CLOSED at shutdown."""
        if not self._frames and not self._closed:
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout)
            except TimeoutError:
                return None
        if self._closed:
            return CLOSED
        frame = self._frames.popleft()
        self._bytes -= len(frame)
        return frame


class Hub:
    __slots__ = ("_closed", "_max_bytes", "_max_events", "_max_tabs", "_tabs")

    def __init__(
        self,
        max_tabs: int = MAX_TABS,
        max_events: int = MAX_TAB_EVENTS,
        max_bytes: int = MAX_TAB_BYTES,
    ) -> None:
        self._max_tabs = max_tabs
        self._max_events = max_events
        self._max_bytes = max_bytes
        self._tabs: set[Tab] = set()
        self._closed = False

    def open(self, greeting: Iterable[bytes], owner: object = None) -> Tab:
        """A tab of ``owner``, the session it was opened with."""
        if len(self._tabs) >= self._max_tabs:
            raise TooManyTabsError
        tab = Tab(self._max_events, self._max_bytes, owner)
        for frame in greeting:
            tab.push(frame)
        if self._closed:
            tab.close()
        self._tabs.add(tab)
        return tab

    def leave(self, tab: Tab) -> None:
        self._tabs.discard(tab)

    def end(self, owner: object) -> None:
        """End the streams of one session's tabs."""
        for tab in [tab for tab in self._tabs if tab.owner is owner]:
            tab.close()
            self.leave(tab)

    def publish(self, frame: bytes) -> None:
        for tab in self._tabs:
            tab.push(frame)

    def tab_count(self) -> int:
        return len(self._tabs)

    def close(self) -> None:
        """End every tab's stream (console shutdown)."""
        self._closed = True
        for tab in self._tabs:
            tab.close()
