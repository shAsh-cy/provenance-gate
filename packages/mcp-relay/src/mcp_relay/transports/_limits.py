"""The answer size limit and the relay's own in-band refusals.

Responsibility: the one number that bounds an upstream answer on every
transport, and the JSON-RPC error codes a transport puts in place of an answer
it refused (too large), did not get (failed) or waited too long for. The SDK
hands such an error to the one call it belongs to, and ``refusal`` turns its
code into a typed exception. A server that sends one of these codes itself only
picks another fixed error text. It must not hold upstream text.
"""

from __future__ import annotations

import logging
from typing import Final

from mcp.shared.exceptions import MCPError
from mcp_types import REQUEST_TIMEOUT, ErrorData

from mcp_relay.errors import AnswerTooLargeError, UpstreamError, UpstreamTimeout

logger = logging.getLogger(__name__)

MAX_ANSWER_BYTES: Final = 32 * 1024 * 1024
"""Longest answer accepted from an upstream server, counted while it is read."""

TOO_LARGE: Final = ErrorData(code=-32091, message="relay: answer too large")
FAILED: Final = ErrorData(code=-32092, message="relay: connection failed")
TIMED_OUT: Final = ErrorData(code=-32093, message="relay: timed out")

_BY_CODE: Final[dict[int, type[UpstreamError]]] = {
    TOO_LARGE.code: AnswerTooLargeError,
    TIMED_OUT.code: UpstreamTimeout,
    REQUEST_TIMEOUT: UpstreamTimeout,
}
_IN_STREAM: Final = (TOO_LARGE, TIMED_OUT)


def refusal(server_id: str, exc: MCPError) -> UpstreamError:
    """The typed exception for an error a call got instead of an answer.

    In an event stream the SDK reports a refusal under its own code, with the
    refusal's message at the end of the text.
    """
    for data in _IN_STREAM:
        if exc.error.message.endswith(data.message):
            kind = _BY_CODE[data.code]
            break
    else:
        kind = _BY_CODE.get(exc.error.code, UpstreamError)
    if kind is AnswerTooLargeError:
        # The client gets the code of any failed answer, so the log says which it was.
        logger.warning("upstream %s: refused an answer over the size limit", server_id)
    return kind(server_id, type(exc).__name__)
