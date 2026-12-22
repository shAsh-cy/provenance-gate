"""Results the gateway returns instead of forwarding a call.

Responsibility: build error results whose text is a fixed code and a fixed
short message, with the code, decision id and context id in ``_meta``. The
messages are constants: nothing from a tool result, an argument or an
upstream ever reaches them. It must not decide whether a call is denied.
"""

from __future__ import annotations

from mcp_relay.types import JsonObject, ToolResult

from provgate import wire
from provgate.errors import ErrorCode

MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.DENIED_TRUSTED_ACTION: "blocked: an input is below the integrity this tool requires",
    ErrorCode.DENIED_FLOW: "blocked: data would reach a recipient who may not read it",
    ErrorCode.DENIED_POLICY: "blocked by operator policy",
    ErrorCode.APPROVAL_REQUIRED: "blocked until a person approves this exact call",
    ErrorCode.APPROVAL_RATE_LIMITED: "blocked: too many approval requests in this context",
    ErrorCode.TOOL_NOT_PINNED: "tool is not pinned; the operator must approve the server",
    ErrorCode.TOOL_CHANGED: "tool changed since approval; the operator must approve it again",
    ErrorCode.UPSTREAM_UNAVAILABLE: "upstream server unavailable",
    ErrorCode.UPSTREAM_TIMEOUT: "upstream server timed out",
    ErrorCode.OUTCOME_UNKNOWN: "the gateway stopped before the server answered; the call may"
    " have taken effect",
    ErrorCode.REQUEST_TOO_LARGE: "request too large",
}
DEFAULT_MESSAGE = "blocked"

APPROVABLE = frozenset(
    {ErrorCode.DENIED_TRUSTED_ACTION, ErrorCode.DENIED_FLOW, ErrorCode.APPROVAL_REQUIRED}
)
"""Denials a person may override for one exact call: the kernel's P-T and P-F, and an
operator forbid marked ``@approval("required")`` (ADR 0015). Other operator policy
denials are final."""


def denial(code: ErrorCode, decision_id: str, context_id: str) -> ToolResult:
    meta: JsonObject = {
        wire.ERROR_CODE: code.value,
        wire.DECISION_ID: decision_id,
        wire.CONTEXT_ID: context_id,
    }
    return ToolResult.error(code.value, MESSAGES.get(code, DEFAULT_MESSAGE), meta)
