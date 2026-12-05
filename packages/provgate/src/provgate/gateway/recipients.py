"""Recipients of a call, extracted from its arguments.

Responsibility: compile each configured tool's sink spec once at startup with
the policy kernel's compiler, and on each call return the sorted, distinct
recipients P-F compares with readers. Extraction itself is the kernel's
:func:`provgate.policy.kernel.extract_recipients`, so the gateway and the
kernel can never disagree about who a call sends data to. A value that cannot
be read yields :data:`UNREADABLE`, which only readers ANY on public data
include: an unreadable recipient never disappears from the check. It must not decide
policy.
"""

from __future__ import annotations

from collections.abc import Mapping

from mcp_relay.types import ToolCall

from provgate.config import GatewayConfig
from provgate.policy.kernel import (
    UNPARSED_RECIPIENT,
    CompiledSink,
    compile_sink,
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
        sink = self._tools.get((call.server_id, call.tool))
        if sink is None:
            sink = self._defaults.get(call.server_id)
        if sink is None:
            return ()
        return extract_recipients(sink, call.arguments)
