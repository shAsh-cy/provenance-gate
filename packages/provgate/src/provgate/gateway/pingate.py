"""The pin gate: only pinned, unchanged tools are listed or callable (I7).

Responsibility: on every upstream tool list, record the manifest with the
``PinStore`` and return only the tools the pin allows; on every call, refuse
a tool that is unpinned or changed with a fixed error. A blocked call checks
the store again with the last listed manifest, so an approval made with
``provgate pin approve`` takes effect without a restart. It also answers
``tool_pinned`` for the labelers and the labelling stage.

Bound: one status and one manifest per upstream server the relay lists; the
relay lists only configured servers, so the maps never exceed the config.
It must not decide policy or label results.
"""

from __future__ import annotations

from collections.abc import Sequence

from mcp_relay.interceptor import CallNext
from mcp_relay.types import ToolCall, ToolDef, ToolResult

from provgate.errors import ErrorCode
from provgate.gateway.denials import denial
from provgate.gateway.recorder import Recorder
from provgate.gateway.seams import IdentitySource, IdSource
from provgate.ports import PinStatus, PinStore


class PinGate:
    __slots__ = ("_identities", "_ids", "_pins", "_recorder", "_statuses", "_tools")

    def __init__(
        self, pins: PinStore, identities: IdentitySource, recorder: Recorder, ids: IdSource
    ) -> None:
        self._pins = pins
        self._identities = identities
        self._recorder = recorder
        self._ids = ids
        self._statuses: dict[str, PinStatus] = {}
        self._tools: dict[str, list[ToolDef]] = {}

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        self._tools[server_id] = list(tools)
        status = self._observe(server_id)
        return [tool for tool in tools if not status.blocked(tool.name)]

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        if self.tool_pinned(call.server_id, call.tool):
            return await call_next(call)
        status = self._observe(call.server_id) if call.server_id in self._tools else None
        if status is not None and not status.blocked(call.tool):
            return await call_next(call)
        return denial(_code(status, call.tool), self._ids.new_id(), call.context_id)

    def tool_pinned(self, server_id: str, tool: str) -> bool:
        status = self._statuses.get(server_id)
        return status is not None and not status.blocked(tool)

    def status(self, server_id: str) -> PinStatus | None:
        return self._statuses.get(server_id)

    def _observe(self, server_id: str) -> PinStatus:
        identity = self._identities.identity(server_id)
        status = self._pins.observe(server_id, identity, self._tools[server_id])
        if self._statuses.get(server_id) != status:
            self._recorder.pin(status)
        self._statuses[server_id] = status
        return status


def _code(status: PinStatus | None, tool: str) -> ErrorCode:
    if status is None or status.state == "unpinned" or status.identity_changed:
        return ErrorCode.TOOL_NOT_PINNED
    if any(c.tool == tool and c.change == "changed" for c in status.changes):
        return ErrorCode.TOOL_CHANGED
    return ErrorCode.TOOL_NOT_PINNED
