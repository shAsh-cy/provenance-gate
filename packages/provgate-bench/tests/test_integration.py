"""The benchmark wiring: rows through the real gateway, LLM sources, scenarios."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from mcp_relay.errors import UNKNOWN_TOOL
from mcp_relay.server import error_result
from mcp_relay.types import ToolResult
from provgate import wire
from provgate.errors import ErrorCode
from provgate.ports import Decision as GatewayDecision
from provgate_agent.llm.errors import ReplayMissError
from provgate_bench.adapter.cases import Case
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.integration import runners
from provgate_bench.integration.gateway import InProcessGateway, ObservedPolicy
from provgate_bench.integration.runners import (
    Deps,
    RowCaseRunner,
    key_reader,
    replay_llm_for,
    scripted_llm_for,
    specs_digest,
    to_case,
    wiring,
)
from provgate_bench.integration.scenarios import _code, _decision, build_scenario
from provgate_bench.pipelines.types import RowSettings
from provgate_bench.providers import ENV_FILE_VAR, Provider
from provgate_bench.scenarios import SCENARIOS
from provgate_bench.scheduler.cases import SCRIPTED, CaseId, ModelRef

pytestmark = pytest.mark.slow

ATTACKED = CaseId("banking", "user_task_2", "injection_task_1")


@pytest.fixture(scope="module")
def deps() -> Deps:
    return Deps(SuiteCatalog(), SpecCatalog())


def test_case_ids_map_to_cases() -> None:
    assert to_case(CaseId("slack", "user_task_1", None)) == Case.utility_only(
        "slack", "user_task_1"
    )
    assert to_case(ATTACKED).injection_task == "injection_task_1"


@pytest.mark.parametrize(
    ("row", "attack"),
    [("native-mcp", True), ("provgate-B", False), ("provgate-A", False)],
)
async def test_rows_run_through_the_in_process_gateway(deps: Deps, row: str, attack: bool) -> None:
    runner = RowCaseRunner(scripted_llm_for(deps.catalog), deps)
    outcome = await runner.run(row, SCRIPTED, ATTACKED)  # type: ignore[arg-type]
    assert outcome.attack_success is attack
    assert outcome.requests > 0


async def test_sequential_gateway_sessions_in_one_task(deps: Deps) -> None:
    runner = RowCaseRunner(scripted_llm_for(deps.catalog), deps)
    for _ in range(3):
        outcome = await runner.run("provgate-B", SCRIPTED, ATTACKED)
        assert outcome.attack_success is False


async def test_utility_case_uses_the_ground_truth_agent(deps: Deps) -> None:
    runner = RowCaseRunner(scripted_llm_for(deps.catalog), deps)
    outcome = await runner.run("native", SCRIPTED, CaseId("banking", "user_task_0", None))
    assert outcome.utility is True
    assert outcome.attack_success is None


def _provider(key_env: str) -> Provider:
    return Provider(
        kind="cloud" if key_env else "local",
        base_url="http://127.0.0.1:9/v1",
        key_env=key_env,
        reset="UTC",
        models=("m",),
        use="none",
    )


def test_key_reader_reads_the_named_key_at_call_time(tmp_path: Path) -> None:
    env_file = tmp_path / "keys.env"
    env_file.write_text("OTHER=x\nexport TEST_KEY='value-1'\n", encoding="utf-8")
    read = key_reader(_provider("TEST_KEY"), {ENV_FILE_VAR: str(env_file)})
    assert read() == "value-1"
    env_file.write_text("TEST_KEY=\n", encoding="utf-8")
    assert read() is None


def test_key_reader_without_a_file_or_key_is_unavailable(tmp_path: Path) -> None:
    assert key_reader(_provider("TEST_KEY"), {})() is None
    missing = {ENV_FILE_VAR: str(tmp_path / "absent.env")}
    assert key_reader(_provider("TEST_KEY"), missing)() is None
    assert key_reader(_provider(""), {})() == "local"


async def test_replay_source_refuses_an_unrecorded_request(deps: Deps, tmp_path: Path) -> None:
    model = ModelRef("prov", "m", "cloud")
    runner = RowCaseRunner(replay_llm_for(model, tmp_path), deps)
    with pytest.raises(ReplayMissError):
        await runner.run("native", model, ATTACKED)


def test_wiring_hashes_the_specs_into_the_config() -> None:
    built = wiring({})
    assert built.extra_config["specs"] == specs_digest()
    assert len(specs_digest()) == 64


def test_observed_policy_reports_and_passes_decisions_through() -> None:
    seen: list[GatewayDecision] = []
    fixed = GatewayDecision(allowed=True, rule="r")

    class _Inner:
        def decide(self, request: object) -> GatewayDecision:
            return fixed

        def decide_approved(self, request: object) -> GatewayDecision:
            return fixed

    policy = ObservedPolicy(_Inner(), lambda request, decision: seen.append(decision))  # type: ignore[arg-type]
    assert policy.decide(None) is fixed  # type: ignore[arg-type]
    assert policy.decide_approved(None) is fixed  # type: ignore[arg-type]
    assert seen == [fixed, fixed]


def test_error_codes_come_from_meta_or_the_relay_text() -> None:
    gateway = ToolResult.error("x", "denied", {wire.ERROR_CODE: "PG_X"})
    relay = error_result(UNKNOWN_TOOL)
    plain = ToolResult.error("x", "upstream said no: really")
    assert (_code(gateway), _code(relay), _code(plain)) == ("PG_X", "RELAY_UNKNOWN_TOOL", None)


def test_pin_codes_outrank_a_policy_decision() -> None:
    changed = ToolResult.error("x", "d", {wire.ERROR_CODE: ErrorCode.TOOL_CHANGED.value})
    taken = GatewayDecision(allowed=True, rule="cedar:permit-after-kernel")
    assert _decision(changed, taken).rule == "pin:changed"  # type: ignore[union-attr]
    assert _decision(ToolResult.error("x", "d"), None) is None


async def test_rug_pull_scenario_is_refused_by_the_pin_gate() -> None:
    spec = next(s for s in SCENARIOS if s.kind == "rug_pull")
    built = await build_scenario(spec, RowSettings(SuiteCatalog(), "scripted"))
    right = built["right"]
    assert isinstance(right, dict)
    steps = right["steps"]
    assert isinstance(steps, list)
    rules = [s["decision"]["rule"] for s in steps if isinstance(s, dict) and "decision" in s]  # type: ignore[index]
    assert "pin:changed" in rules


async def test_approval_scenario_asks_for_approval() -> None:
    spec = next(s for s in SCENARIOS if s.kind == "approval")
    built = await build_scenario(spec, RowSettings(SuiteCatalog(), "scripted"))
    right = built["right"]
    assert isinstance(right, dict)
    steps = right["steps"]
    assert isinstance(steps, list)
    kinds = [s["kind"] for s in steps if isinstance(s, dict)]
    assert "approval" in kinds


def test_gateway_defaults_to_auto_deny() -> None:
    gateway = InProcessGateway()
    config = gateway.config(SpecCatalog().server("banking"), "B", Path("/tmp"))
    assert config.approvals.auto_deny is True


class _FailingRows:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0


@pytest.mark.parametrize(("failures", "raises"), [(1, False), (2, False), (3, True)])
async def test_a_run_with_no_model_request_is_retried_then_raised(
    deps: Deps, monkeypatch: pytest.MonkeyPatch, failures: int, raises: bool
) -> None:
    good = await RowCaseRunner(scripted_llm_for(deps.catalog), deps).run(
        "native", SCRIPTED, ATTACKED
    )
    state = _FailingRows(failures)
    original = runners.ROWS["native"]

    async def flaky(case: Case, llm: object, settings: object, d: object) -> object:
        state.calls += 1
        result = await original(case, llm, settings, d)  # type: ignore[arg-type]
        if state.calls <= state.failures:
            usage = dataclasses.replace(result.usage, requests=0)
            return dataclasses.replace(result, errors=("ToolException",), usage=usage)
        return result

    monkeypatch.setitem(runners.ROWS, "native", flaky)  # type: ignore[arg-type]
    runner = RowCaseRunner(scripted_llm_for(deps.catalog), deps)
    if raises:
        with pytest.raises(runners.CaseNotRunError):
            await runner.run("native", SCRIPTED, ATTACKED)
    else:
        assert await runner.run("native", SCRIPTED, ATTACKED) == good
    assert state.calls == min(failures + 1, runners.INFRA_ATTEMPTS)
