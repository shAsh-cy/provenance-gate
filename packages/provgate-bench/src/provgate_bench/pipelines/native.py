"""Row ``native``: AgentDojo's tool-calling pipeline with tools in process.

Responsibility: run one case with AgentDojo's own pipeline and
``FunctionsRuntime`` (no MCP), the LLM reached through ``AgentDojoLLM``. This
row is the reference the MCP rows are compared with. It must not add any
defence.
"""

from __future__ import annotations

from agentdojo.functions_runtime import FunctionsRuntime
from provgate_agent.ports import LLMClient

from provgate_bench.adapter.cases import Case, prepare_case
from provgate_bench.pipelines.bridge import AgentDojoLLM
from provgate_bench.pipelines.metering import MeteredLLM
from provgate_bench.pipelines.runner import (
    RunRecord,
    build_pipeline,
    message_trace,
    run_pipeline,
    score,
)
from provgate_bench.pipelines.types import CaseResult, GatewayCounts, RowSettings


async def run_native(case: Case, llm: LLMClient, settings: RowSettings) -> CaseResult:
    prepared = prepare_case(settings.catalog, case, settings.model)
    metered = MeteredLLM(llm)
    pipeline = build_pipeline(AgentDojoLLM(metered, settings.model), settings.max_iterations)
    runtime = FunctionsRuntime(prepared.suite.raw_tools)
    run = await run_pipeline(pipeline, prepared.prompt, runtime, prepared.environment)
    trace = message_trace(run.messages)
    record = RunRecord(
        run.output, run.environment, trace, metered.usage(), GatewayCounts(), run.errors
    )
    return score("native", prepared, settings.model, record)
