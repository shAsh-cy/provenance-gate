"""Server-sent events, read and written.

Responsibility: split a byte stream into the data of its events with a bound
on what is held, and frame the console's own events. It must not interpret the
data.
"""

from __future__ import annotations

from provgate_console.contract import dump
from provgate_console.errors import GatewayAnswerError
from provgate_console.shapes import JsonObject

# The gateway bounds a request body at 1 MiB by default; an approval event
# carries those arguments, escaped, and little else.
MAX_EVENT_BYTES = 4 * 1024 * 1024
KEEPALIVE = b": keepalive\n\n"


def frame(event: JsonObject) -> bytes:
    return b"data: " + dump(event).encode("ascii") + b"\n\n"


class SseReader:
    """Feed it chunks; it returns the data of each completed event."""

    __slots__ = ("_data", "_held", "_limit", "_line")

    def __init__(self, limit: int = MAX_EVENT_BYTES) -> None:
        self._limit = limit
        self._line = bytearray()
        self._data: list[bytes] = []
        self._held = 0

    def feed(self, chunk: bytes) -> list[bytes]:
        done: list[bytes] = []
        *lines, rest = chunk.split(b"\n")
        for part in lines:
            self._extend(part)
            self._end_line(done)
        self._extend(rest)
        return done

    def _extend(self, part: bytes) -> None:
        self._held += len(part)
        if self._held > self._limit:
            raise GatewayAnswerError("the gateway sent an event above the size limit")
        self._line += part

    def _end_line(self, done: list[bytes]) -> None:
        line = bytes(self._line).removesuffix(b"\r")
        self._line.clear()
        if line.startswith(b"data:"):
            self._data.append(line[5:].removeprefix(b" "))
            return
        if line:
            self._held = sum(map(len, self._data))  # a comment or another field: not kept
            return
        if self._data:
            done.append(b"\n".join(self._data))
        self._data.clear()
        self._held = 0
