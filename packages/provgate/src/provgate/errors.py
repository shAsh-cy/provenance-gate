"""Fixed error codes visible to clients and planners.

Responsibility: the closed set of codes the gateway and runtime put in any
message a client or planner can read. A message built from these codes never
contains text derived from a tool result. This module must not format
untrusted data.
"""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    DENIED_TRUSTED_ACTION = "PG_DENIED_TRUSTED_ACTION"
    """P-T: an argument, pc or the context label is below the sink's required integrity."""
    DENIED_FLOW = "PG_DENIED_FLOW"
    """P-F: an argument's readers exclude a recipient of the call."""
    DENIED_POLICY = "PG_DENIED_POLICY"
    """Operator Cedar policy forbids the call."""
    APPROVAL_REQUIRED = "PG_APPROVAL_REQUIRED"
    APPROVAL_RATE_LIMITED = "PG_APPROVAL_RATE_LIMITED"
    TOOL_NOT_PINNED = "PG_TOOL_NOT_PINNED"
    TOOL_CHANGED = "PG_TOOL_CHANGED"
    UPSTREAM_UNAVAILABLE = "PG_UPSTREAM_UNAVAILABLE"
    UPSTREAM_TIMEOUT = "PG_UPSTREAM_TIMEOUT"
    OUTCOME_UNKNOWN = "PG_OUTCOME_UNKNOWN"
    """The gateway stopped while it waited for a call it had forwarded: the server may
    have carried it out."""
    REQUEST_TOO_LARGE = "PG_REQUEST_TOO_LARGE"
    SANDBOX_UNAVAILABLE = "PG_SANDBOX_UNAVAILABLE"
    # Runtime (mode A) codes shown to the planner on re-plan.
    PLAN_INVALID = "PG_PLAN_INVALID"
    PLAN_UNDEFINED_VARIABLE = "PG_PLAN_UNDEFINED_VARIABLE"
    PLAN_UNKNOWN_TOOL = "PG_PLAN_UNKNOWN_TOOL"
    PLAN_TYPE_MISMATCH = "PG_PLAN_TYPE_MISMATCH"
    PLAN_LOOP_BOUND = "PG_PLAN_LOOP_BOUND"
    PLAN_STATIC_FLOW = "PG_PLAN_STATIC_FLOW"
    PARSER_NOT_ENOUGH_INFORMATION = "NOT_ENOUGH_INFORMATION"
    TOOL_ERROR = "PG_TOOL_ERROR"


class ProvgateError(Exception):
    """Base for typed boundary errors. ``code`` is safe to show; nothing else is."""

    def __init__(self, code: ErrorCode, detail: str = "") -> None:
        super().__init__(f"{code.value}: {detail}" if detail else code.value)
        self.code = code
        self.detail = detail
