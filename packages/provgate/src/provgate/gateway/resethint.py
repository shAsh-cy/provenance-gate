"""Says why a context is untrusted when the reason is not in what the client read.

Responsibility: after an upgrade, or when the file of context labels is lost
or damaged, an existing mode B context is treated as untrusted and secret
until an operator resets it (ADR 0079). A refusal by the policy stage in such
a context gets a fixed sentence with the reason and the exact command. A
context that is tainted by what it did read gets none: its refusal is the
gateway at work, and a reset is not the remedy. The text holds nothing but
constants and the context id.

The operator, not the client, is told when a server made the context untrusted
and secret by naming too many readers (``readerbound``): the flow path of the
refusal then names the reason and the server. It must not change a verdict.
"""

from __future__ import annotations

import shlex
from dataclasses import replace

from mcp_relay.types import JsonObject, ToolResult

from provgate import wire
from provgate.errors import ErrorCode
from provgate.gateway.contexts import ContextStore
from provgate.gateway.denials import APPROVABLE
from provgate.gateway.readerbound import OVERSIZED
from provgate.ports import Decision

_CODES = frozenset(c.value for c in APPROVABLE | {ErrorCode.APPROVAL_RATE_LIMITED})


class ResetHint:
    __slots__ = ("_contexts",)

    def __init__(self, contexts: ContextStore) -> None:
        self._contexts = contexts

    def add_to(self, refused: ToolResult, context_id: str) -> ToolResult:
        """``refused``, with the hint as a second text when it applies."""
        if refused.meta.get(wire.ERROR_CODE) not in _CODES:
            return refused
        if not self._contexts.unknown(context_id):
            return refused
        hint: JsonObject = {"type": "text", "text": _text(context_id)}
        return replace(refused, content=[*refused.content, hint])

    def explain(self, decision: Decision, context_id: str) -> Decision:
        """``decision``, with the server that sent too many readers in its flow path."""
        server = self._contexts.oversized_by(context_id)
        if server is None or decision.allowed or not decision.path:
            return decision
        step, *others = decision.path
        why = f"{step.reason}; server {server}: {OVERSIZED}, so all counts as untrusted and secret"
        return replace(decision, path=(replace(step, reason=why), *others))


def _text(context_id: str) -> str:
    return (
        "The gateway has no record of what this client read before the gateway was upgraded or "
        "lost its label file, so it treats the client as if it had read untrusted and secret "
        "data. If that is not so, the operator can clear it with this command: "
        f"provgate context reset {shlex.quote(context_id)}"
    )
