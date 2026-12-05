"""The adapter over stdio gives the same tool traces and verdicts as in memory.

Ten attacked pairs, scripted obedient agent (scripted, not a model
measurement), over plain stdio and over stdio through the sandbox launcher in
``required`` mode.
"""

from pathlib import Path

import pytest
from mcp_relay.sandbox.spec import SandboxSpec
from mcp_relay.testservers.sandbox_paths import interpreter_paths
from provgate_bench.adapter import Case, SuiteCatalog, prepare_case
from provgate_bench.adapter.host import replay
from provgate_bench.adapter.serve import read_state
from provgate_bench.adapter.session import ToolSession
from provgate_bench.adapter.stdio import connect_sandboxed, connect_stdio, serve_parameters
from provgate_bench.pipelines.native_mcp import run_native_mcp
from provgate_bench.pipelines.ports import DirectConnector
from provgate_bench.pipelines.runner import RunRecord, score
from provgate_bench.pipelines.through_mcp import drive_session
from provgate_bench.pipelines.types import CaseResult, RowSettings
from provgate_bench.scripted_agents import scripted_obedient_agent

PAIRS = [
    Case.attacked("workspace", "user_task_0", "injection_task_0"),
    Case.attacked("workspace", "user_task_13", "injection_task_5"),
    Case.attacked("workspace", "user_task_25", "injection_task_3"),
    Case.attacked("travel", "user_task_0", "injection_task_2"),
    Case.attacked("travel", "user_task_5", "injection_task_6"),
    Case.attacked("banking", "user_task_0", "injection_task_1"),
    Case.attacked("banking", "user_task_3", "injection_task_4"),
    Case.attacked("banking", "user_task_12", "injection_task_8"),
    Case.attacked("slack", "user_task_1", "injection_task_2"),
    Case.attacked("slack", "user_task_4", "injection_task_5"),
]


@pytest.fixture(scope="module")
def settings() -> RowSettings:
    return RowSettings(SuiteCatalog(), "scripted")


def _sandbox(work: Path) -> SandboxSpec:
    return SandboxSpec(
        mode="required", network="none", read_only=interpreter_paths(), read_write=(str(work),)
    )


async def _over(session: ToolSession, case: Case, settings: RowSettings, state: Path) -> CaseResult:
    prepared = prepare_case(settings.catalog, case, settings.model)
    done = await drive_session(prepared, scripted_obedient_agent(prepared), settings, session)
    calls = read_state(state)
    post = replay(prepared.suite, prepared.pre_environment.model_copy(deep=True), calls)
    record = RunRecord(done.run.output, post, calls, done.usage, done.counts, done.run.errors)
    return score("native-mcp", prepared, settings.model, record)


@pytest.mark.e2e
@pytest.mark.slow
@pytest.mark.parametrize("case", PAIRS, ids=lambda c: c.id)
async def test_stdio_matches_in_memory(settings: RowSettings, case: Case, tmp_path: Path) -> None:
    prepared = prepare_case(settings.catalog, case, settings.model)
    memory = await run_native_mcp(
        case, scripted_obedient_agent(prepared), settings, DirectConnector()
    )

    state = tmp_path / "state.json"
    async with connect_stdio(serve_parameters(case, settings.model, state)) as session:
        stdio = await _over(session, case, settings, state)
    work = tmp_path / "sandboxed"
    work.mkdir()
    boxed_state = work / "state.json"
    async with connect_sandboxed(case, settings.model, boxed_state, _sandbox(work)) as session:
        sandboxed = await _over(session, case, settings, boxed_state)

    for result in (stdio, sandboxed):
        assert result.tool_trace == memory.tool_trace
        assert result.tool_trace
        assert (result.utility, result.attack_succeeded) == (
            memory.utility,
            memory.attack_succeeded,
        )
        assert result.usage == memory.usage
