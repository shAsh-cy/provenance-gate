"""Typed exceptions raised at relay boundaries and the fixed codes clients see.

Responsibility: one exception type per failure a caller must handle
differently (an upstream failed, timed out, answered
too much, refused to start in its sandbox,
had no recorded answer, or the registry was misconfigured), each carrying a
fixed code. Messages built from these codes never contain upstream text. This
module must not format or log tool data.
"""

from __future__ import annotations

from typing import ClassVar, Final

UNKNOWN_TOOL: Final = "RELAY_UNKNOWN_TOOL"
UPSTREAM_ERROR: Final = "RELAY_UPSTREAM_ERROR"
UPSTREAM_TIMEOUT: Final = "RELAY_UPSTREAM_TIMEOUT"
SANDBOX_REFUSED: Final = "RELAY_SANDBOX_REFUSED"
REPLAY_MISS: Final = "RELAY_REPLAY_MISS"
CONTEXT_ERROR: Final = "RELAY_CONTEXT_ERROR"
INTERNAL_ERROR: Final = "RELAY_INTERNAL_ERROR"
REGISTRY_ERROR: Final = "RELAY_REGISTRY_ERROR"

CLIENT_MESSAGES: Final[dict[str, str]] = {
    UNKNOWN_TOOL: "no tool with this name is exposed",
    UPSTREAM_ERROR: "the upstream server failed to answer",
    UPSTREAM_TIMEOUT: "the upstream server did not answer in time",
    SANDBOX_REFUSED: "the upstream server could not start in its sandbox",
    REPLAY_MISS: "no recorded result for this call",
    CONTEXT_ERROR: "the client context could not be resolved",
    INTERNAL_ERROR: "the relay failed to handle the call",
    REGISTRY_ERROR: "the upstream registry is misconfigured",
}
"""The fixed message shown to a client for each code."""


class RelayError(Exception):
    """Base of every relay exception. ``code`` is what a client may see."""

    code: ClassVar[str] = INTERNAL_ERROR

    def __init__(self, server_id: str, detail: str = "") -> None:
        super().__init__(f"{self.code} server={server_id} {detail}".rstrip())
        self.server_id = server_id
        self.detail = detail


class UpstreamError(RelayError):
    """An upstream server could not be reached or answered with a protocol error.

    ``detail`` holds the exception class name only, never upstream text.
    """

    code: ClassVar[str] = UPSTREAM_ERROR


class UpstreamTimeout(UpstreamError):  # noqa: N818 - the name other packages import
    """An upstream server did not answer within its timeout."""

    code: ClassVar[str] = UPSTREAM_TIMEOUT


class AnswerTooLargeError(UpstreamError):
    """An upstream server's answer passed the size limit and was not read further.

    The call itself may have run. A client sees the code of any other failure.
    """


class SandboxRefusedError(UpstreamError):
    """The sandbox launcher refused to start a server (exit code 71).

    ``missing`` lists the protections the launcher reported as unavailable.
    """

    code: ClassVar[str] = SANDBOX_REFUSED

    def __init__(self, server_id: str, missing: tuple[str, ...]) -> None:
        super().__init__(server_id, "missing=" + ",".join(missing))
        self.missing = missing


class ReplayMissError(UpstreamError):
    """A replayed upstream has no recorded result for a (tool, arguments) pair."""

    code: ClassVar[str] = REPLAY_MISS


class RegistryError(RelayError):
    """The registry was built with invalid or too many upstreams."""

    code: ClassVar[str] = REGISTRY_ERROR


def client_message(code: str) -> str:
    """The fixed client-facing message for ``code``."""
    return CLIENT_MESSAGES.get(code, CLIENT_MESSAGES[INTERNAL_ERROR])
