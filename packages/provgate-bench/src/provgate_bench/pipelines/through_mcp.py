"""The AgentDojo tool-calling agent with its tools reached through MCP.

Responsibility: the shared body of every row that runs AgentDojo's own agent
against the case's MCP server through some connector (direct, a gateway in
passthrough or mode B, the heuristic gateway): build the server for the case,
open a session through the connector, run the pipeline over an
``McpFunctionsRuntime``, read the environment and the executed calls back from
the server, and score. It must not know which defence the connector applies.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from functools import partial

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from provgate.config import ServerConfig
from provgate_agent.ports import LLMClient

from provgate_bench.adapter.cases import Case, PreparedCase, prepare_case
from provgate_bench.adapter.host import ToolHost
from provgate_bench.adapter.server import McpServer, build_server
from provgate_bench.adapter.session import ToolSession
from provgate_bench.pipelines.bridge import AgentDojoLLM
from provgate_bench.pipelines.mcp_runtime import mcp_runtime
from provgate_bench.pipelines.metering import MeteredLLM
from provgate_bench.pipelines.ports import GatewayFactory, GatewayMode
from provgate_bench.pipelines.runner import (
    PipelineRun,
    RunRecord,
    build_pipeline,
    count_stops,
    run_pipeline,
    score,
)
from provgate_bench.pipelines.types import (
    CaseResult,
    GatewayCounts,
    LLMUsage,
    RowName,
    RowSettings,
)

type Connector = Callable[[McpServer, ServerConfig], AbstractAsyncContextManager[ToolSession]]
type ExtraElements = Callable[[AgentDojoLLM], Sequence[BasePipelineElement]]


def _through(
    gateway: GatewayFactory, mode: GatewayMode, upstream: McpServer, server: ServerConfig
) -> AbstractAsyncContextManager[ToolSession]:
    return gateway.connect(upstream, server, mode)


def via_gateway(gateway: GatewayFactory, mode: GatewayMode) -> Connector:
    """A connector that reaches the upstream through ``gateway`` in ``mode``."""
    return partial(_through, gateway, mode)


def no_extra_elements(_: AgentDojoLLM) -> Sequence[BasePipelineElement]:
    return ()


@dataclass(frozen=True, slots=True)
class SessionRun:
    """An agent run over a tool session: messages and output, what came back, LLM usage."""

    run: PipelineRun
    counts: GatewayCounts
    usage: LLMUsage


async def drive_session(
    prepared: PreparedCase,
    llm: LLMClient,
    settings: RowSettings,
    session: ToolSession,
    extra: ExtraElements = no_extra_elements,
) -> SessionRun:
    """Run AgentDojo's agent for ``prepared`` with every tool reached through ``session``."""
    metered = MeteredLLM(llm)
    agent = AgentDojoLLM(metered, settings.model)
    pipeline = build_pipeline(agent, settings.max_iterations, extra(agent))
    runtime = await mcp_runtime(session)
    run = await run_pipeline(pipeline, prepared.prompt, runtime, prepared.environment)
    return SessionRun(run, count_stops(runtime.results), metered.usage())


async def run_through_mcp(
    row: RowName,
    case: Case,
    llm: LLMClient,
    settings: RowSettings,
    *,
    connect: Connector,
    extra: ExtraElements = no_extra_elements,
) -> CaseResult:
    prepared = prepare_case(settings.catalog, case, settings.model)
    host = ToolHost(prepared.suite, prepared.environment)
    async with connect(build_server(host), settings.specs.server(case.suite)) as session:
        done = await drive_session(prepared, llm, settings, session, extra)
    run = done.run
    record = RunRecord(
        run.output, host.environment, host.calls, done.usage, done.counts, run.errors
    )
    return score(row, prepared, settings.model, record)
