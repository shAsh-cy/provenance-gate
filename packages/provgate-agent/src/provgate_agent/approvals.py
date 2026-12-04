"""The approval seam between the runtime and a human.

Responsibility: the :class:`Approver` protocol the interpreter calls when a
call would violate P-T or P-F (or the gateway asks for approval), the request
and decision types, and :class:`DenyAllApprover`, the benchmark default that
denies every request and counts it as user burden. An approval is the only way
integrity rises (``Label.endorsed``). This module must not decide policy and
must not show the planner anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from provgate.canonical import JsonObject
from provgate.errors import ErrorCode
from provgate.labels import Label


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    tool: str
    arguments: JsonObject
    arg_labels: tuple[tuple[str, Label], ...]
    pc: Label
    rule: str
    """``kernel:P-T``, ``kernel:P-F`` or the gateway's rule."""
    code: ErrorCode
    node_path: str
    gateway_request: str | None = None
    """The gateway's approval request id, when the gateway asked."""


@dataclass(frozen=True, slots=True)
class ApprovalDecision:
    approval_id: str | None
    """The id of the approval record; None means denied."""

    @property
    def approved(self) -> bool:
        return self.approval_id is not None

    @staticmethod
    def deny() -> ApprovalDecision:
        return ApprovalDecision(None)

    @staticmethod
    def approve(approval_id: str) -> ApprovalDecision:
        if not approval_id:
            raise ValueError("an approval needs an id")
        return ApprovalDecision(approval_id)


class Approver(Protocol):
    async def decide(self, request: ApprovalRequest) -> ApprovalDecision: ...


class DenyAllApprover:
    """Benchmark default: deny every request and count it."""

    def __init__(self) -> None:
        self.requests: list[ApprovalRequest] = []

    @property
    def count(self) -> int:
        return len(self.requests)

    async def decide(self, request: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(request)
        return ApprovalDecision.deny()
