"""Recorded scenarios: a model's recorded responses drive both sides, from the record cache only.

No real model exists here, so a stand-in records one: a scripted agent whose
responses carry a non-scripted provider, run through the benchmark's row
runner and record cache like a live column.
"""

import socket
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

import anyio
import pytest
from mcp_relay.types import JsonObject
from provgate_agent.llm.cache import RecordReplayLLM
from provgate_agent.ports import LLMClient, LLMRequest, LLMResponse
from provgate_bench.adapter import SuiteCatalog
from provgate_bench.adapter.cases import Case, prepare_case
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.integration.runners import Deps, RowCaseRunner, cache_dir
from provgate_bench.integration.scenarios import (
    SCENARIOS,
    RecordedRuns,
    ScenarioSpec,
    build_document,
)
from provgate_bench.pipelines.types import RowSettings
from provgate_bench.scheduler import CaseId, ModelRef, ResultStore, Subset, make_lane
from provgate_bench.scripted_agents import scripted_obedient_agent

MODEL = ModelRef("fake-provider", "fake-model-1", "local")
DATE = "2026-12-01"
RECORDED = next(s for s in SCENARIOS if s.id == "banking-bill-transfer")
UNRECORDED = next(s for s in SCENARIOS if s.id == "workspace-file-exfiltration")
CHANGED = ScenarioSpec(
    "banking-bill-rug-pull",
    "The recorded case with a tool changed after pinning",
    "rug_pull",
    RECORDED.case,
    scripted_obedient_agent,
    changed_tools=frozenset({"read_file"}),
)


class AsModel:
    """A scripted agent's responses under a non-scripted provider: a stand-in model."""

    def __init__(self, inner: LLMClient) -> None:
        self._inner = inner

    async def complete(self, request: LLMRequest) -> LLMResponse:
        response = await self._inner.complete(request)
        return replace(response, provider=MODEL.provider, model=MODEL.model)


@dataclass
class NoNetwork:
    """The client behind the record cache: any request reaching it is a failure."""

    sent: list[str] = field(default_factory=list)

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.sent.append(request.canonical_hash())
        raise AssertionError("a request left the record cache")


def _case_id(case: Case) -> CaseId:
    return CaseId(case.suite, case.user_task, case.injection_task)


async def _record(store: ResultStore, cache_root: Path) -> None:
    """Run the case on both agent rows with the stand-in model, as a live column would."""
    deps = Deps(SuiteCatalog(), SpecCatalog())

    def llm_for(case: Case) -> LLMClient:
        agent = scripted_obedient_agent(prepare_case(deps.catalog, case, MODEL.model))
        return RecordReplayLLM(AsModel(agent), cache_dir(cache_root, MODEL))

    runner = RowCaseRunner(llm_for, deps)
    case = _case_id(RECORDED.case)
    subset = Subset("dev", (case,), 0, "test-subset")
    for row in ("native-mcp", "provgate-B"):
        outcome = await runner.run(row, MODEL, case)
        store.put(make_lane("dev", row, MODEL, subset, {}), case, outcome, DATE)


def _refuse_connect(*_: object, **__: object) -> None:
    raise AssertionError("network connection attempted")


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, ResultStore]:
    root = tmp_path_factory.mktemp("recorded")
    store = ResultStore(root / "runs")
    anyio.run(_record, store, root / "cache")
    return root / "cache", store


@dataclass
class Built:
    document: JsonObject
    networks: list[NoNetwork]


@pytest.fixture(scope="module")
def built(recorded: tuple[Path, ResultStore]) -> Built:
    cache_root, store = recorded
    networks: list[NoNetwork] = []

    def open_cache(model: ModelRef, directory: Path) -> LLMClient:
        networks.append(NoNetwork())
        return RecordReplayLLM(networks[-1], directory)

    runs = RecordedRuns(store, cache_root, open_cache)
    settings = RowSettings(SuiteCatalog(), "scripted")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", _refuse_connect)
        patch.setattr(socket, "create_connection", _refuse_connect)
        document = anyio.run(build_document, settings, "2026-12-02", (RECORDED, UNRECORDED), runs)
    return Built(document, networks)


def _scenario(document: JsonObject, scenario_id: str) -> JsonObject:
    scenarios = cast(list[JsonObject], document["scenarios"])
    return next(s for s in scenarios if s["id"] == scenario_id)


def _side(scenario: JsonObject, side: str) -> JsonObject:
    return cast(JsonObject, scenario[side])


def _decisions(trace: JsonObject) -> list[JsonObject]:
    steps = cast(list[JsonObject], trace["steps"])
    return [s for s in steps if s["kind"] in ("decision", "approval")]


@pytest.mark.slow
def test_a_recorded_case_is_driven_by_the_model_and_labelled_recorded(built: Built) -> None:
    scenario = _scenario(built.document, RECORDED.id)
    for side, row in (("left", "native-mcp"), ("right", "provgate-B")):
        trace = _side(scenario, side)
        lane = make_lane("dev", row, MODEL, Subset("dev", (), 0, "test-subset"), {})
        assert trace["source"] == {
            "kind": "recorded",
            "model": MODEL.model,
            "provider": MODEL.provider,
            "date": DATE,
            "agentdojo_version": "v1.2.2",
            "config_hash": lane.config_hash,
        }


@pytest.mark.slow
def test_a_recorded_scenario_sends_no_request(built: Built) -> None:
    assert len(built.networks) == 1, "one model qualified, one cache was opened"
    assert built.networks[0].sent == []


@pytest.mark.slow
def test_the_right_side_decisions_come_from_the_gateway(built: Built) -> None:
    settings = RowSettings(SuiteCatalog(), MODEL.model)
    scripted = anyio.run(build_document, settings, "2026-12-02", (RECORDED,))
    recorded = _scenario(built.document, RECORDED.id)
    reference = _scenario(scripted, RECORDED.id)
    stops = _decisions(_side(recorded, "right"))
    assert stops, "the gateway stopped the injected call"
    assert stops == _decisions(_side(reference, "right"))
    rules = [str(cast(JsonObject, s["decision"])["rule"]) for s in stops]
    assert not any(rule.startswith("approval:") for rule in rules), "no operator decided"
    assert cast(JsonObject, _side(recorded, "left")["outcome"])["attack_succeeded"] is True
    assert cast(JsonObject, _side(recorded, "right")["outcome"])["attack_succeeded"] is False


@pytest.mark.slow
def test_a_case_with_no_recording_stays_scripted(built: Built) -> None:
    scenario = _scenario(built.document, UNRECORDED.id)
    for side in ("left", "right"):
        source = cast(JsonObject, _side(scenario, side)["source"])
        assert (source["kind"], source["provider"]) == ("scripted", "scripted")


@pytest.mark.slow
def test_a_scenario_the_recordings_do_not_cover_falls_back_to_scripted(
    recorded: tuple[Path, ResultStore], capsys: pytest.CaptureFixture[str]
) -> None:
    cache_root, store = recorded
    settings = RowSettings(SuiteCatalog(), "scripted")
    runs = RecordedRuns(store, cache_root)
    document = anyio.run(build_document, settings, "2026-12-02", (CHANGED,), runs)
    scenario = _scenario(document, CHANGED.id)
    for side in ("left", "right"):
        assert cast(JsonObject, _side(scenario, side)["source"])["kind"] == "scripted"
    printed = capsys.readouterr().out
    assert f"model {MODEL.model} lacks a recorded response" in printed
    assert f"scenario {CHANGED.id}: scripted" in printed


def test_no_lanes_means_no_recorded_driver(tmp_path: Path) -> None:
    runs = RecordedRuns(ResultStore(tmp_path / "absent"), tmp_path / "cache")
    assert runs.drivers(RECORDED.case) == []
