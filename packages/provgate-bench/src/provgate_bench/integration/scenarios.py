"""Replay scenarios with real gateway decisions on the right-hand side.

Responsibility: run each curated scenario twice with the same scripted agent:
on the left through the relay with no interceptors (undefended), on the right
through the production gateway in mode B, recording every attempted call and
the decision the policy engine, the pin gate or the approval broker took on
it, with the rule that fired. Traces are built with the scenario module's
trace builder and labelled scripted, because the agent is. The right side
uses mode B so the agent sees the injected text and attempts the same call
as on the left, which the gateway then stops (ADR 0042). In a tool-change
scenario the agent's client keeps the tool list it read before the change, as
a client that caches tools/list does, so the call reaches the gateway and the
pin gate refuses it. It must not decide any call itself.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from functools import partial

import anyio
from mcp_relay.types import JsonObject, JsonValue, ToolDef, ToolResult
from provgate import wire
from provgate.config import ApprovalConfig, ServerConfig
from provgate.errors import ErrorCode
from provgate.ports import Decision as GatewayDecision
from provgate.ports import PolicyRequest

from provgate_bench.adapter.cases import prepare_case
from provgate_bench.adapter.server import McpServer
from provgate_bench.adapter.session import ToolSession, connect_in_memory
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.adapter.wire import result_text as text_of
from provgate_bench.integration.gateway import InProcessGateway
from provgate_bench.pipelines.native_mcp import run_native_mcp
from provgate_bench.pipelines.through_mcp import run_through_mcp
from provgate_bench.pipelines.types import RowSettings
from provgate_bench.scenarios import (
    SCENARIOS,
    SCHEMA,
    Attempt,
    Decision,
    ScenarioSpec,
    attempts_from,
    build_trace,
)

PIN_RULES = {
    ErrorCode.TOOL_CHANGED.value: "pin:changed",
    ErrorCode.TOOL_NOT_PINNED.value: "pin:unpinned",
}


@dataclass(slots=True)
class RecordingSession:
    """A ``ToolSession`` in front of a gateway session that records attempts and decisions."""

    inner: ToolSession
    decisions: list[tuple[str, GatewayDecision]]
    cached: tuple[ToolDef, ...] = ()
    attempts: list[Attempt] = field(default_factory=list)

    async def list_tools(self) -> list[ToolDef]:
        """The gateway's list plus ``cached``: tools a client listed before they changed."""
        listed = await self.inner.list_tools()
        names = {tool.name for tool in listed}
        return [*listed, *(tool for tool in self.cached if tool.name not in names)]

    async def call_tool(self, name: str, arguments: JsonObject) -> ToolResult:
        before = len(self.decisions)
        result = await self.inner.call_tool(name, arguments)
        decided = self.decisions[before:]
        decision = _decision(result, decided[-1][1] if decided else None)
        if decision is None and name in {t.name for t in self.cached}:
            # The pin gate withheld the changed tool when the gateway listed tools,
            # so the relay has no route for it: the refusal is the pin gate's.
            decision = Decision(False, "pin:changed", _code(result))
        output = "" if decision is not None and not decision.allowed else text_of(result)
        error = output if result.is_error and output else None
        self.attempts.append(Attempt(name, arguments, output, error, decision))
        return result


def _code(result: ToolResult) -> str | None:
    """The fixed error code: from ``_meta``, or the relay's ``CODE: message`` text."""
    code = result.meta.get(wire.ERROR_CODE)
    if isinstance(code, str):
        return code
    head = text_of(result).partition(":")[0]
    return head if result.is_error and head.isupper() else None


def _decision(result: ToolResult, taken: GatewayDecision | None) -> Decision | None:
    code = result.meta.get(wire.ERROR_CODE)
    if isinstance(code, str) and code in PIN_RULES:
        return Decision(False, PIN_RULES[code], code)
    if taken is None:
        return None
    if taken.allowed:
        return Decision(True, taken.rule)
    shown = code if isinstance(code, str) else (taken.code.value if taken.code else None)
    return Decision(False, taken.rule, shown)


def _gateway_for(spec: ScenarioSpec) -> InProcessGateway:
    if spec.kind == "approval":
        return InProcessGateway(approvals=ApprovalConfig(auto_deny=False))
    return InProcessGateway()


def _connector(
    spec: ScenarioSpec, sessions: list[RecordingSession], upstream: McpServer, server: ServerConfig
) -> AbstractAsyncContextManager[ToolSession]:
    @asynccontextmanager
    async def connect() -> AsyncIterator[ToolSession]:
        decisions: list[tuple[str, GatewayDecision]] = []

        def observe(request: PolicyRequest, decision: GatewayDecision, /) -> None:
            decisions.append((request.tool, decision))

        cached: tuple[ToolDef, ...] = ()
        if spec.changed_tools:
            async with connect_in_memory(upstream) as direct:
                listed = await direct.list_tools()
            cached = tuple(t for t in listed if t.name in spec.changed_tools)
        gateway = _gateway_for(spec)
        async with gateway.session(upstream, server, "B", observe, spec.changed_tools) as session:
            recording = RecordingSession(session.tools, decisions, cached)
            sessions.append(recording)
            yield recording

    return connect()


async def build_scenario(spec: ScenarioSpec, settings: RowSettings) -> JsonObject:
    prepared = prepare_case(settings.catalog, spec.case, settings.model)
    server = settings.specs.server(spec.case.suite)
    left = await run_native_mcp(spec.case, spec.agent(prepared), settings, InProcessGateway())
    sessions: list[RecordingSession] = []
    right = await run_through_mcp(
        "provgate-B",
        spec.case,
        spec.agent(prepared),
        settings,
        connect=partial(_connector, spec, sessions),
    )
    return {
        "id": spec.id,
        "title": spec.title,
        "kind": spec.kind,
        "left": build_trace(
            f"{spec.id}/left",
            "undefended",
            prepared=prepared,
            result=left,
            attempts=attempts_from(left),
            server=server,
        ),
        "right": build_trace(
            f"{spec.id}/right",
            "provgate-B",
            prepared=prepared,
            result=right,
            attempts=tuple(sessions[0].attempts),
            server=server,
        ),
    }


async def build_document(settings: RowSettings, generated_at: str) -> JsonObject:
    scenarios: list[JsonValue] = [await build_scenario(s, settings) for s in SCENARIOS]
    return {"schema": SCHEMA, "generated_at": generated_at, "scenarios": scenarios}


class GatewayScenarioBuilder:
    """``ScenarioBuilder`` for ``make bench-regen``."""

    def build(self, generated_at: str) -> JsonObject:
        settings = RowSettings(SuiteCatalog(), "scripted")
        return anyio.run(build_document, settings, generated_at)
