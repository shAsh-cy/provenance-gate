"""The pin gate: only pinned, unchanged tools are listed or callable (I7).

Responsibility: on every upstream tool list, record the manifest with the
``PinStore`` and list to the client only tools whose upstream definition
matches the approved pin, served from the pin (never the definitions the
server just sent), with known secret values redacted from description,
schemas and annotations (threat T7). On every call, make sure the server's tool list is at
most ``pin_ttl`` seconds old, listing the server again before forwarding when
it is older, and refuse a tool that is unpinned or changed with a fixed error,
recording the refusal as a decision (ADR 0060). Listings may complete out of
order: one that began before the last applied listing may block a tool but
never unblock one, so it cannot reopen a change a newer listing saw; its
definitions are not kept, so the store's observation and later re-checks stay
those of the newest listing. A blocked
call checks the store again with the last listed manifest, so an approval made
with ``provgate pin approve`` takes effect without a restart. It also answers ``tool_pinned`` for
the labelers and the labelling stage.

Bound: one status, one manifest, two times and one lock per upstream
server the relay lists; the relay lists only configured servers, so the maps
never exceed the config. It must not decide policy or label results.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from dataclasses import dataclass, replace

from mcp_relay.interceptor import CallNext
from mcp_relay.registry import listing_started
from mcp_relay.types import ToolCall, ToolDef, ToolResult

from provgate.errors import ErrorCode
from provgate.gateway.denials import denial
from provgate.gateway.recorder import Recorder
from provgate.gateway.seams import IdentitySource, IdSource
from provgate.gateway.stages import PIN_MICROS
from provgate.ports import Clock, PinStatus, PinStore
from provgate.secrets.redactor import Redactor


@dataclass(frozen=True, slots=True)
class PinFreshness:
    """How old an upstream tool list may be when a call is forwarded."""

    clock: Clock
    ttl_seconds: float


class PinGate:
    __slots__ = (
        "_applied",
        "_checked_at",
        "_freshness",
        "_identities",
        "_ids",
        "_locks",
        "_pins",
        "_recorder",
        "_redactor",
        "_statuses",
        "_tools",
        "called",
    )

    def __init__(
        self,
        pins: PinStore,
        identities: IdentitySource,
        recorder: Recorder,
        ids: IdSource,
        redactor: Redactor,
        *,
        freshness: PinFreshness,
    ) -> None:
        self.called = False
        """Whether a client called any tool, allowed or not, since the start."""
        self._pins = pins
        self._redactor = redactor
        self._identities = identities
        self._recorder = recorder
        self._ids = ids
        self._freshness = freshness
        self._statuses: dict[str, PinStatus] = {}
        self._tools: dict[str, list[ToolDef]] = {}
        self._checked_at: dict[str, float] = {}
        self._applied: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        status = self.observe_listing(server_id, list(tools), listing_started())
        return self.visible(server_id, status)

    def visible(self, server_id: str, status: PinStatus) -> list[ToolDef]:
        """What a client may see of a server with ``status``: its approved tools,
        without those that are blocked."""
        approved = self._pins.approved_tools(server_id)
        return [self._redacted(tool) for tool in approved if not status.blocked(tool.name)]

    def observe_listing(
        self, server_id: str, tools: list[ToolDef], started: float | None
    ) -> PinStatus:
        """Observe a listing of ``server_id`` that began at ``started`` on the
        freshness clock (None when unknown).

        Listings overlap, so they may complete out of order. A listing that
        began no earlier than the last applied one replaces it. Any other one
        may block a tool but never unblock one: a tool it would make callable
        keeps the definition of the last applied listing (ADR 0060).
        """
        applied = self._applied.get(server_id)
        if applied is None or (started is not None and started >= applied):
            self._applied[server_id] = -math.inf if started is None else started
            self._tools[server_id] = tools
            return self._observe(server_id)
        return self._observe_late(server_id, tools)

    def _observe_late(self, server_id: str, tools: list[ToolDef]) -> PinStatus:
        """Apply what a late listing blocks, but keep the applied listing's
        definitions, in the gate and as the store's observation: a re-check
        after ``pin approve`` and the manifest the operator approves are the
        newest the gate has seen, not the stale ones. The late listing is only
        compared with the pin (``PinStore.compare``), so the store's observation
        is never the stale manifest, not even for a moment."""
        before = self._statuses[server_id]
        identity = self._identities.identity(server_id)
        status = self._pins.compare(server_id, identity, tools)
        approved = {t.name for t in self._pins.approved_tools(server_id)}
        reopened = _reopened(before, status, approved)
        if reopened:
            kept = {t.name: t for t in self._tools[server_id]}
            tools = [
                kept[t.name] if t.name in reopened else t
                for t in tools
                if t.name not in reopened or t.name in kept
            ]
            status = self._pins.compare(server_id, identity, tools)
        return self._apply(server_id, status)

    def _redacted(self, tool: ToolDef) -> ToolDef:
        redact = self._redactor.redact_json
        input_schema = redact(tool.input_schema)
        output_schema = None if tool.output_schema is None else redact(tool.output_schema)
        annotations = None if tool.annotations is None else redact(tool.annotations)
        return replace(
            tool,
            description=self._redactor.redact_text(tool.description),
            input_schema=input_schema if isinstance(input_schema, dict) else {},
            output_schema=output_schema if isinstance(output_schema, dict) else None,
            annotations=annotations if isinstance(annotations, dict) else None,
        )

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        self.called = True
        server_id = call.server_id
        mark = self._recorder.mark()
        if server_id not in self._tools:
            return self._refuse(call, None, mark)
        await self._refresh_if_stale(server_id, self._freshness.clock.monotonic())
        if self.tool_pinned(server_id, call.tool):
            return await self._forward(call, call_next, mark)
        status = self._observe(server_id)
        if not status.blocked(call.tool):
            return await self._forward(call, call_next, mark)
        return self._refuse(call, status, mark)

    async def _forward(self, call: ToolCall, call_next: CallNext, mark: float | None) -> ToolResult:
        """Pass the call on, with the time the gate took when someone watches (ADR 0077)."""
        if mark is None:
            return await call_next(call)
        token = PIN_MICROS.set(self._recorder.micros_since(mark))
        try:
            return await call_next(call)
        finally:
            PIN_MICROS.reset(token)

    def _refuse(self, call: ToolCall, status: PinStatus | None, mark: float | None) -> ToolResult:
        code = _code(status, call.tool)
        decision_id = self._ids.new_id()
        self._recorder.pin_blocked(decision_id, call, code, self._recorder.micros_since(mark))
        return denial(code, decision_id, call.context_id)

    def _stale(self, server_id: str, arrived: float) -> bool:
        """No observed listing of ``server_id`` began at most ``pin_ttl`` before
        ``arrived``. With ``pin_ttl`` 0 every call needs its own listing."""
        checked = self._checked_at.get(server_id)
        ttl = self._freshness.ttl_seconds
        return checked is None or ttl <= 0 or arrived - checked > ttl

    async def _refresh_if_stale(self, server_id: str, arrived: float) -> None:
        """List ``server_id`` again unless a listing that began at most ``pin_ttl``
        before the call arrived is already observed. One listing per server at a
        time; a call that waited reuses a listing that is fresh for it."""
        if not self._stale(server_id, arrived):
            return
        lock = self._locks.setdefault(server_id, asyncio.Lock())
        async with lock:
            if not self._stale(server_id, arrived):
                return
            started = self._freshness.clock.monotonic()
            tools = await self._identities.list_tools(server_id)
            self.observe_listing(server_id, tools, started)
            self._checked_at[server_id] = started

    def tool_pinned(self, server_id: str, tool: str) -> bool:
        status = self._statuses.get(server_id)
        return status is not None and not status.blocked(tool)

    def status(self, server_id: str) -> PinStatus | None:
        return self._statuses.get(server_id)

    def _observe(self, server_id: str) -> PinStatus:
        identity = self._identities.identity(server_id)
        status = self._pins.observe(server_id, identity, self._tools[server_id])
        return self._apply(server_id, status)

    def _apply(self, server_id: str, status: PinStatus) -> PinStatus:
        if self._statuses.get(server_id) != status:
            self._recorder.pin(status)
        self._statuses[server_id] = status
        return status


def _reopened(before: PinStatus, after: PinStatus, approved: set[str]) -> set[str]:
    """Tools ``before`` blocks that ``after`` makes callable. Only an approved
    tool, or one ``before`` lists as changed, can be callable."""
    names = approved | {c.tool for c in before.changes}
    return {name for name in names if before.blocked(name) and not after.blocked(name)}


def _code(status: PinStatus | None, tool: str) -> ErrorCode:
    if status is None or status.state == "unpinned" or status.identity_changed:
        return ErrorCode.TOOL_NOT_PINNED
    if any(c.tool == tool and c.change == "changed" for c in status.changes):
        return ErrorCode.TOOL_CHANGED
    return ErrorCode.TOOL_NOT_PINNED
