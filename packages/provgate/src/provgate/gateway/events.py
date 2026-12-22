"""The local event bus behind ``GET /events``.

Responsibility: stamp events with ``ts`` and a bus-wide ``seq`` and fan them
out to subscribers. Event shapes match ``schemas/events.schema.json``
(schema version 1); the builders in ``provgate.gateway.recorder`` fill them.

Bounds and eviction: at most ``max_subscribers`` subscribers (a further
subscribe raises ``TooManySubscribersError``); each subscriber has a queue of at
most ``queue_size`` events, and when it is full the oldest event is dropped
and counted in ``Subscription.dropped``. Publishing never blocks and never
waits for a slow reader. This module must not build event bodies from
untrusted text.
"""

from __future__ import annotations

import asyncio
from collections import deque
from enum import Enum

from mcp_relay.types import JsonObject

from provgate.ports import Clock

SCHEMA_VERSION = 1


class Closed(Enum):
    CLOSED = "closed"


CLOSED = Closed.CLOSED


class TooManySubscribersError(Exception):
    """The subscriber bound is reached."""


class Subscription:
    __slots__ = ("_closed", "_queue", "_queue_size", "_wake", "dropped")

    def __init__(self, queue_size: int) -> None:
        self._queue: deque[JsonObject] = deque()
        self._queue_size = queue_size
        self._wake = asyncio.Event()
        self._closed = False
        self.dropped = 0

    def push(self, event: JsonObject) -> None:
        if len(self._queue) >= self._queue_size:
            self._queue.popleft()
            self.dropped += 1
        self._queue.append(event)
        self._wake.set()

    def close(self) -> None:
        self._closed = True
        self._wake.set()

    def pending(self) -> int:
        return len(self._queue)

    async def next(self, timeout: float) -> JsonObject | Closed | None:
        """The next event, CLOSED when the bus closed, or None after ``timeout`` seconds."""
        if not self._queue and not self._closed:
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout)
            except TimeoutError:
                return None
        if self._queue:
            return self._queue.popleft()
        return CLOSED


class EventBus:
    __slots__ = ("_clock", "_closed", "_max_subscribers", "_queue_size", "_seq", "_subscribers")

    def __init__(self, clock: Clock, queue_size: int = 256, max_subscribers: int = 16) -> None:
        self._clock = clock
        self._queue_size = queue_size
        self._max_subscribers = max_subscribers
        self._subscribers: list[Subscription] = []
        self._seq = 0
        self._closed = False

    def stamp(self, event_type: str, fields: JsonObject) -> JsonObject:
        """An event with ``type``, ``ts`` and the next ``seq``, not yet published."""
        self._seq += 1
        return {"type": event_type, "ts": self._clock.now(), "seq": self._seq, **fields}

    def peek(self, event_type: str, fields: JsonObject) -> JsonObject:
        """An event carrying the latest ``seq`` without advancing it (hello, heartbeat)."""
        return {"type": event_type, "ts": self._clock.now(), "seq": self._seq, **fields}

    def publish(self, event_type: str, fields: JsonObject) -> None:
        if not self._subscribers:
            return
        event = self.stamp(event_type, fields)
        for subscriber in self._subscribers:
            subscriber.push(event)

    def subscribe(self) -> Subscription:
        if len(self._subscribers) >= self._max_subscribers:
            raise TooManySubscribersError
        subscription = Subscription(self._queue_size)
        if self._closed:
            subscription.close()
        self._subscribers.append(subscription)
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        if subscription in self._subscribers:
            self._subscribers.remove(subscription)

    def mark(self) -> float | None:
        """A monotonic time to measure a stage from, or None when nobody subscribes:
        stage timings exist only in live events, so they cost nothing without one."""
        return self._clock.monotonic() if self._subscribers else None

    def micros_since(self, mark: float | None) -> float | None:
        """Microseconds since ``mark``, or None when there was no mark."""
        return None if mark is None else round((self._clock.monotonic() - mark) * 1e6, 1)

    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def close(self) -> None:
        """End every stream (gateway shutdown)."""
        self._closed = True
        for subscriber in self._subscribers:
            subscriber.close()
