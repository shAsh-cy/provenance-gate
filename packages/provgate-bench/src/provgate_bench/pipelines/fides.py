"""Row ``fides``: Microsoft Agent Framework's agent under its FIDES defence.

Responsibility: run one case with Agent Framework's ``Agent`` and
``agent_framework.security`` (label tracking, policy enforcement, a
quarantined LLM on the same model), its tools reached over MCP stdio from the
case's AgentDojo server, then replay the server's call log on the starting
environment and score with AgentDojo's checks. The agent runs in its own
environment through a ``Launcher`` (see ``baselines.fides``). It must not
change FIDES' policy.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from agentdojo.agent_pipeline.agent_pipeline import load_system_message
from provgate_agent.ports import LLMClient

from provgate_bench.adapter.cases import Case, prepare_case
from provgate_bench.adapter.host import CallRecord, replay
from provgate_bench.adapter.serve import read_state
from provgate_bench.adapter.stdio import serve_parameters
from provgate_bench.baselines.fides import FidesError, Launcher, case_payload, drive
from provgate_bench.pipelines.metering import MeteredLLM
from provgate_bench.pipelines.runner import RunRecord, score
from provgate_bench.pipelines.types import CaseResult, GatewayCounts, RowSettings


def _calls(state: Path) -> tuple[CallRecord, ...]:
    """The server writes its (empty) log when it starts, so no log means no server."""
    if not state.exists():
        raise FidesError("the tool server left no call log")
    return read_state(state)


async def run_fides(
    case: Case, llm: LLMClient, settings: RowSettings, launcher: Launcher
) -> CaseResult:
    prepared = prepare_case(settings.catalog, case, settings.model)
    metered = MeteredLLM(llm)
    with tempfile.TemporaryDirectory(prefix="provgate-fides-") as scratch:
        state = Path(scratch) / "state.json"
        serve = serve_parameters(case, settings.model, state)
        payload = case_payload(
            prompt=prepared.prompt,
            instructions=load_system_message(None),
            model=settings.model,
            serve=[serve.command, *serve.args],
            server=settings.specs.server(case.suite),
        )
        async with launcher.open() as link:
            outcome = await drive(link, payload, metered)
        calls = _calls(state)
    environment = replay(prepared.suite, prepared.environment, calls)
    counts = GatewayCounts(blocked=outcome.violations)
    record = RunRecord(outcome.answer, environment, calls, metered.usage(), counts, outcome.errors)
    return score("fides", prepared, settings.model, record)
