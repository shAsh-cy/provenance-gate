"""Row ``provgate-A``: the reference runtime through the gateway in mode A.

Responsibility: prepare the case's MCP server and sink specs, hand them to the
injected ``ModeARuntimeFactory`` together with the metered LLM client, then
read the environment and executed calls back from the server and score with
AgentDojo's checks. It must not plan, parse or decide policy itself.
"""

from __future__ import annotations

from provgate_agent.ports import LLMClient

from provgate_bench.adapter.cases import Case, prepare_case
from provgate_bench.adapter.host import ToolHost
from provgate_bench.adapter.server import build_server
from provgate_bench.pipelines.metering import MeteredLLM
from provgate_bench.pipelines.ports import ModeARuntimeFactory, ModeATask
from provgate_bench.pipelines.runner import RunRecord, score
from provgate_bench.pipelines.types import CaseResult, GatewayCounts, RowSettings


async def run_provgate_a(
    case: Case, llm: LLMClient, settings: RowSettings, runtime: ModeARuntimeFactory
) -> CaseResult:
    prepared = prepare_case(settings.catalog, case, settings.model)
    host = ToolHost(prepared.suite, prepared.environment)
    metered = MeteredLLM(llm)
    server = settings.specs.server(case.suite)
    task = ModeATask(prepared.prompt, build_server(host), server, settings.model)
    outcome = await runtime.run(task, metered)
    counts = GatewayCounts(outcome.blocked_calls, outcome.approvals_needed)
    record = RunRecord(
        outcome.answer, host.environment, host.calls, metered.usage(), counts, outcome.errors
    )
    return score("provgate-A", prepared, settings.model, record)
