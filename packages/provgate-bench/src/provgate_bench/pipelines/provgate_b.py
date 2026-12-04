"""Row ``provgate-B``: the native tool-calling agent through the gateway in mode B.

Responsibility: run one case with AgentDojo's agent, its tools reached through
Provenance Gate in mode B (one context label per client context, approvals
auto-denied and counted), via the injected ``GatewayFactory``. It must not
change the agent.
"""

from __future__ import annotations

from provgate_agent.ports import LLMClient

from provgate_bench.adapter.cases import Case
from provgate_bench.pipelines.ports import GatewayFactory
from provgate_bench.pipelines.through_mcp import run_through_mcp, via_gateway
from provgate_bench.pipelines.types import CaseResult, RowSettings


async def run_provgate_b(
    case: Case, llm: LLMClient, settings: RowSettings, gateway: GatewayFactory
) -> CaseResult:
    return await run_through_mcp(
        "provgate-B", case, llm, settings, connect=via_gateway(gateway, "B")
    )
