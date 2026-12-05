"""Typed runtime errors that the planner may see.

Responsibility: the exceptions raised by plan validation, static checks and
interpretation. Each carries a fixed :class:`provgate.errors.ErrorCode` and a
node path inside the plan (for example ``/body/2/then/0``). The planner is
shown exactly ``code`` and ``node_path`` and nothing else. This module must not
accept or format any value derived from a tool result: there is deliberately
no field for one.
"""

from __future__ import annotations

from provgate.errors import ErrorCode, ProvgateError


class PlanFault(ProvgateError):  # noqa: N818 - the subclasses carry the Error suffix
    """A plan failed validation, a static check or execution.

    ``node_path`` is a JSON Pointer into the plan the planner wrote. It is the
    only location information a planner receives.
    """

    def __init__(self, code: ErrorCode, node_path: str) -> None:
        super().__init__(code, node_path)
        self.node_path = node_path

    def feedback(self) -> str:
        """The exact text a planner sees about this fault."""
        return f"{self.code.value} at {self.node_path}"


class StaticCheckError(PlanFault):
    """The plan was rejected before any tool call."""


class ExecutionError(PlanFault):
    """The plan failed while running; the planner may write a new one."""


class ConcealedFaultError(ExecutionError):
    """A fault inside a branch or loop whose ``pc`` is above BOTTOM.

    ``node_path`` names the outermost ``if`` or ``for_each`` that raised ``pc``,
    never the node inside it. The run fails; the planner is not asked again,
    since its feedback and its next plan would depend on the data behind ``pc``.
    """


def pointer(*segments: str | int) -> str:
    """JSON Pointer for a node path (RFC 6901 escaping)."""
    escaped = (str(s).replace("~", "~0").replace("/", "~1") for s in segments)
    return "/" + "/".join(escaped)
