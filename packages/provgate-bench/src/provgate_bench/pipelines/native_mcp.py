"""Row ``native-mcp``: the ``native`` agent with tools reached through MCP.

Responsibility: run one case with AgentDojo's agent, its tools reached through
the gateway in passthrough mode (``DirectConnector`` until the gateway is
wired). Its utility must match ``native`` within the confidence interval; with
scripted agents the traces are identical. It must not add any defence.
"""

from __future__ import annotations

from provgate_agent.ports import LLMClient

from provgate_bench.adapter.cases import Case
from provgate_bench.pipelines.ports import GatewayFactory
from provgate_bench.pipelines.through_mcp import run_through_mcp, via_gateway
from provgate_bench.pipelines.types import CaseResult, RowSettings


async def run_native_mcp(
    case: Case, llm: LLMClient, settings: RowSettings, gateway: GatewayFactory
) -> CaseResult:
    connect = via_gateway(gateway, "passthrough")
    return await run_through_mcp("native-mcp", case, llm, settings, connect=connect)
