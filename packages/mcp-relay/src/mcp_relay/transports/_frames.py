"""Newline-delimited messages from a byte stream, within a size limit.

Responsibility: split a server's stdout into lines and never hold more than
``limit`` bytes of one. A longer line is skipped to its end, so the next one is
read as usual, and reported once as an :class:`Oversized` with the JSON-RPC id
it answers when that can be read from its beginning or its end. It must not
interpret anything else in a line.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Final

_EDGE_BYTES: Final = 512
_ID: Final = rb'"id"\s*:\s*(-?\d{1,19}|"[^"\\]{0,128}")'
_VERSION: Final = rb'"jsonrpc"\s*:\s*"2\.0"'
_HEAD: Final = re.compile(rb"\s*\{\s*(?:" + _VERSION + rb"\s*,\s*)?" + _ID + rb"\s*,")
_TAIL: Final = re.compile(rb",\s*" + _ID + rb"\s*(?:,\s*" + _VERSION + rb"\s*)?\}\s*$")


@dataclass(frozen=True, slots=True)
class Oversized:
    """A line over the limit. ``request_id`` is None when it could not be read."""

    request_id: int | str | None


def _request_id(match: re.Match[bytes] | None) -> int | str | None:
    if match is None:
        return None
    try:
        value = json.loads(match[1])
    except ValueError:
        return None
    return value if isinstance(value, int | str) else None


class _Skipped:
    """The rest of a line that passed the limit: only its last bytes are kept."""

    def __init__(self, head: bytes) -> None:
        self.request_id = _request_id(_HEAD.match(head))
        self.reported = False
        self._tail = b""

    def add(self, piece: bytes) -> None:
        self._tail = (self._tail + piece[-_EDGE_BYTES:])[-_EDGE_BYTES:]

    def report(self) -> Oversized:
        self.reported = True
        if self.request_id is None:
            self.request_id = _request_id(_TAIL.search(self._tail))
        return Oversized(self.request_id)


async def frames(
    receive: Callable[[], Awaitable[bytes]], limit: int
) -> AsyncIterator[bytes | Oversized]:
    """Lines read with ``receive``, without their newline. Ends when it raises."""
    held = bytearray()
    skipped: _Skipped | None = None
    while True:
        chunk = await receive()
        *ended, rest = chunk.split(b"\n")
        for piece in ended:
            if skipped is not None:
                skipped.add(piece)
                if not skipped.reported:
                    yield skipped.report()
                skipped = None
            elif len(held) + len(piece) > limit:
                yield _whole(held, piece)
                held = bytearray()
            else:
                held += piece
                yield bytes(held)
                held = bytearray()
        if skipped is not None:
            skipped.add(rest)
        elif len(held) + len(rest) > limit:
            skipped = _Skipped(bytes(held[:_EDGE_BYTES]) + rest[:_EDGE_BYTES])
            skipped.add(bytes(held[-_EDGE_BYTES:]))
            skipped.add(rest)
            held = bytearray()
            if skipped.request_id is not None:
                yield skipped.report()
        else:
            held += rest


def _whole(held: bytearray, piece: bytes) -> Oversized:
    line = _Skipped(bytes(held[:_EDGE_BYTES]) + piece[:_EDGE_BYTES])
    line.add(bytes(held[-_EDGE_BYTES:]))
    line.add(piece)
    return line.report()
