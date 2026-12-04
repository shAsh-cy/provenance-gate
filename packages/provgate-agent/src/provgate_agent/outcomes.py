"""Typed outcomes of a tool call as seen by the runtime.

Responsibility: map a :class:`~provgate_agent.ports.LabeledResult` to one of
three outcomes: completed, denied by the gateway (with its fixed code and, when
the gateway opened one, the approval request id), or failed. It must not read
or forward any text of the result.
"""

from __future__ import annotations

from dataclasses import dataclass

from provgate import wire
from provgate.errors import ErrorCode

from provgate_agent.ports import LabeledResult

DENIAL_CODES = frozenset(
    {
        ErrorCode.DENIED_TRUSTED_ACTION,
        ErrorCode.DENIED_FLOW,
        ErrorCode.DENIED_POLICY,
        ErrorCode.APPROVAL_REQUIRED,
        ErrorCode.APPROVAL_RATE_LIMITED,
        ErrorCode.TOOL_NOT_PINNED,
        ErrorCode.TOOL_CHANGED,
    }
)


@dataclass(frozen=True, slots=True)
class Completed:
    result: LabeledResult


@dataclass(frozen=True, slots=True)
class Denied:
    code: ErrorCode
    approval_request: str | None


@dataclass(frozen=True, slots=True)
class Failed:
    code: ErrorCode


type CallOutcome = Completed | Denied | Failed


def classify(result: LabeledResult) -> CallOutcome:
    if not result.is_error:
        return Completed(result)
    code = _code(result.error_code)
    if code in DENIAL_CODES:
        return Denied(code, _approval_request(result))
    return Failed(code)


def _code(raw: str | None) -> ErrorCode:
    try:
        return ErrorCode(raw) if raw is not None else ErrorCode.TOOL_ERROR
    except ValueError:
        return ErrorCode.TOOL_ERROR


def _approval_request(result: LabeledResult) -> str | None:
    meta = result.data.get("_meta")
    value = meta.get(wire.APPROVAL_REQUEST) if isinstance(meta, dict) else None
    return value if isinstance(value, str) and value else None
