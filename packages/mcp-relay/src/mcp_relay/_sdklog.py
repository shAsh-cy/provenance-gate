"""Keeps text from servers and clients out of the log.

Responsibility: the MCP SDK and its HTTP client log what they could not read
together with the bytes themselves: a parse error quotes its input, a redirect
its target. ``contain`` takes over the loggers of those packages. Each of their
records becomes one record of this module with fixed text: the logger, the line
of the package's code, and the class of an exception, never a message, an
argument or a traceback. The level is kept, so what was not shown before is
still not shown. It must not touch any other logger.
"""

from __future__ import annotations

import logging
from typing import Final

SOURCES: Final = ("mcp", "client", "httpx2", "httpcore2", "sse_starlette")
"""``client`` is the name the SDK gives the logger of its client session."""

logger = logging.getLogger(__name__)


class _Reworded(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        if not logger.isEnabledFor(record.levelno):
            return
        exc = record.exc_info[1] if isinstance(record.exc_info, tuple) else None
        logger.log(
            record.levelno,
            "%s, line %d: %s",
            record.name,
            record.lineno,
            "an event" if exc is None else type(exc).__name__,
        )


_HANDLER: Final = _Reworded()


def contain() -> None:
    """Reword what the loggers in ``SOURCES``, and those below them, send. Calling it
    again changes nothing."""
    for name in SOURCES:
        source = logging.getLogger(name)
        source.propagate = False
        source.handlers = [_HANDLER]
