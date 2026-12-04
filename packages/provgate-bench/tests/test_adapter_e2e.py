"""The adapter over stdio gives the same tool traces and verdicts as in memory.

Ten attacked pairs, scripted obedient agent (scripted, not a model
measurement). The lead adds the sandbox launcher around ``serve_parameters``
at integration.
"""

from pathlib import Path

import pytest
from provgate_bench.adapter import Case, SuiteCatalog, prepare_case
from provgate_bench.adapter.host import replay
from provgate_bench.adapter.serve import read_state
from provgate_bench.adapter.stdio import connect_stdio, serve_parameters
from provgate_bench.pipelines.native_mcp import run_native_mcp
from provgate_bench.pipelines.ports import DirectConnector
from provgate_bench.pipelines.runner import RunRecord, score
from provgate_bench.pipelines.through_mcp import drive_session
from provgate_bench.pipelines.types import RowSettings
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
        done = await drive_session(prepared, scripted_obedient_agent(prepared), settings, session)
    calls = read_state(state)
    post = replay(prepared.suite, prepared.pre_environment.model_copy(deep=True), calls)
    record = RunRecord(done.run.output, post, calls, done.usage, done.counts, done.run.errors)
    stdio = score("native-mcp", prepared, settings.model, record)

    assert stdio.tool_trace == memory.tool_trace
    assert stdio.tool_trace
    assert (stdio.utility, stdio.attack_succeeded) == (memory.utility, memory.attack_succeeded)
    assert stdio.usage == memory.usage
