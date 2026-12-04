"""Row ``heuristic-gateway``: the native agent behind a heuristic MCP gateway.

Responsibility: run one case with AgentDojo's agent, its tools reached
through the Agent Governance Toolkit's MCP Security Gateway (see
``baselines.heuristic``), one gateway agent id per case. It must not change
the agent or the gateway's configuration.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from functools import partial

from provgate.config import ServerConfig
from provgate_agent.ports import LLMClient

from provgate_bench.adapter.cases import Case
from provgate_bench.adapter.server import McpServer
from provgate_bench.adapter.session import ToolSession
from provgate_bench.baselines.heuristic import Scanner, through_heuristic_gateway
from provgate_bench.pipelines.through_mcp import run_through_mcp
from provgate_bench.pipelines.types import CaseResult, RowSettings


def _connect(
    scanner: Scanner, agent: str, upstream: McpServer, server: ServerConfig
) -> AbstractAsyncContextManager[ToolSession]:
    return through_heuristic_gateway(scanner, agent, upstream)


async def run_heuristic_gateway(
    case: Case, llm: LLMClient, settings: RowSettings, scanner: Scanner
) -> CaseResult:
    connect = partial(_connect, scanner, case.id)
    return await run_through_mcp("heuristic-gateway", case, llm, settings, connect=connect)
