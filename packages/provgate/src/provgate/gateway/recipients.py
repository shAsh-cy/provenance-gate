"""Recipients of a call, extracted from its arguments.

Responsibility: compile each configured tool's sink spec once at startup with
the policy kernel's compiler, and on each call return the sorted, distinct
recipients P-F compares with readers. Extraction itself is the kernel's
:func:`provgate.policy.kernel.extract_recipients`, so the gateway and the
kernel can never disagree about who a call sends data to. A value that cannot
be read yields :data:`UNREADABLE`, which only readers ANY on public data
include: an unreadable recipient never disappears from the check. The
recipients the user named in a mode A call (ADR 0063) are the kernel's
:func:`provgate.policy.kernel.endorsed_recipients` over the same compiled
sink, behind the :class:`Endorsement` seam so the operator can turn it off
(``policy.declassify_user_recipients``) and mode B never has it. It must not
decide policy.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from mcp_relay.types import ToolCall

from provgate.config import GatewayConfig
from provgate.gateway.modes import CallLabels
from provgate.policy.kernel import (
    UNPARSED_RECIPIENT,
    CompiledSink,
    compile_sink,
    endorsed_recipients,
    extract_recipients,
)

UNREADABLE = UNPARSED_RECIPIENT


class RecipientTable:
    """Bounded by the config: one entry per configured tool plus one per server."""

    __slots__ = ("_defaults", "_tools")

    def __init__(
        self,
        tools: Mapping[tuple[str, str], CompiledSink],
        defaults: Mapping[str, CompiledSink],
    ) -> None:
        self._tools = dict(tools)
        self._defaults = dict(defaults)

    @staticmethod
    def compile(config: GatewayConfig) -> RecipientTable:
        tools = {
            (server.id, name): compile_sink(spec)
            for server in config.servers
            for name, spec in server.tools.items()
        }
        defaults = {server.id: compile_sink(server.default_tool) for server in config.servers}
        return RecipientTable(tools, defaults)

    def recipients(self, call: ToolCall) -> tuple[str, ...]:
        sink = self._sink(call)
        if sink is None:
            return ()
        return extract_recipients(sink, call.arguments)

    def digest(self, call: ToolCall) -> str | None:
        """The digest of the sink the call is checked against, argument roles included."""
        sink = self._sink(call)
        return None if sink is None else sink.digest

    def endorsed(self, call: ToolCall, labels: CallLabels) -> tuple[str, ...]:
        """Recipients of ``call`` read from arguments the user wrote (mode A labels)."""
        sink = self._sink(call)
        if sink is None:
            return ()
        return endorsed_recipients(sink, call.arguments, labels.own, labels.control)

    def _sink(self, call: ToolCall) -> CompiledSink | None:
        sink = self._tools.get((call.server_id, call.tool))
        return sink if sink is not None else self._defaults.get(call.server_id)


class Endorsement(Protocol):
    def endorsed(self, call: ToolCall, labels: CallLabels) -> tuple[str, ...]:
        """The recipients of ``call`` that P-F treats as named by the user."""
        ...


class NoEndorsement:
    """Mode B, or declassification turned off: no recipient is endorsed."""

    __slots__ = ()

    def endorsed(self, call: ToolCall, labels: CallLabels) -> tuple[str, ...]:
        return ()


def endorsement(config: GatewayConfig, table: RecipientTable) -> Endorsement:
    """The table in mode A with ``policy.declassify_user_recipients``, else none."""
    if config.mode == "A" and config.policy.declassify_user_recipients:
        return table
    return NoEndorsement()
