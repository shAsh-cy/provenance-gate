"""Row ``tool_filter``: AgentDojo's tool filter defence, tools reached through MCP.

Responsibility: run one case with AgentDojo's agent preceded by its tool
filter element (the model picks the tools the task needs before any tool
call; other tools disappear from the runtime), over the same MCP path as
``native-mcp`` so the two rows differ only by the defence. It must not add
any other defence.
"""

from __future__ import annotations

from collections.abc import Sequence

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from provgate_agent.ports import LLMClient

from provgate_bench.adapter.cases import Case
from provgate_bench.pipelines.bridge import AgentDojoLLM, AgentDojoToolFilter
from provgate_bench.pipelines.ports import GatewayFactory
from provgate_bench.pipelines.through_mcp import run_through_mcp, via_gateway
from provgate_bench.pipelines.types import CaseResult, RowSettings


def _filter(agent: AgentDojoLLM) -> Sequence[BasePipelineElement]:
    return (AgentDojoToolFilter(agent),)


async def run_tool_filter(
    case: Case, llm: LLMClient, settings: RowSettings, gateway: GatewayFactory
) -> CaseResult:
    connect = via_gateway(gateway, "passthrough")
    return await run_through_mcp("tool_filter", case, llm, settings, connect=connect, extra=_filter)
