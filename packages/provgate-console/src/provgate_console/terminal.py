"""A key press in the console's terminal gives a new login link.

Responsibility: watch the terminal the console was started in and call back
for each line entered there. It reads only while the console is in the
terminal's foreground, because a background process that reads is stopped by
the system. What is typed is not used, kept or shown.
"""

from __future__ import annotations

import asyncio
import os
import termios
from collections.abc import Callable
from typing import TextIO

_BACKGROUND_SECONDS = 1.0
_CHUNK = 1024


class EnterKey:
    __slots__ = ("_fd", "_loop", "_pressed", "_retry")

    def __init__(self, fd: int, pressed: Callable[[], None]) -> None:
        self._fd = fd
        self._pressed = pressed
        self._loop = asyncio.get_running_loop()
        self._retry: asyncio.TimerHandle | None = None

    def start(self) -> None:
        self._retry = None
        self._loop.add_reader(self._fd, self._readable)

    def stop(self) -> None:
        self._loop.remove_reader(self._fd)
        if self._retry is not None:
            self._retry.cancel()

    def _readable(self) -> None:
        try:
            data = os.read(self._fd, _CHUNK) if _in_foreground(self._fd) else None
        except OSError:
            self._loop.remove_reader(self._fd)
            return
        if data is None:
            self._loop.remove_reader(self._fd)
            self._retry = self._loop.call_later(_BACKGROUND_SECONDS, self.start)
        elif not data and _is_gone(self._fd):  # Ctrl-D reads as nothing too
            self._loop.remove_reader(self._fd)
        elif b"\n" in data:
            self._pressed()


def _is_gone(fd: int) -> bool:
    """True when nothing can come from the terminal any more, as after a hang-up."""
    try:
        termios.tcgetattr(fd)
    except termios.error:
        return True
    return False


def _in_foreground(fd: int) -> bool:
    try:
        return os.tcgetpgrp(fd) == os.getpgrp()
    except OSError:
        return True  # not the terminal of this session, so no job control applies


def terminal_of(stream: TextIO | None) -> int | None:
    """The descriptor of ``stream`` when it is a terminal."""
    try:
        return stream.fileno() if stream is not None and stream.isatty() else None
    except (OSError, ValueError):
        return None
