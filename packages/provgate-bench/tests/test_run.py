"""The run command: model selection, pending output without wiring, replay checks."""

import json
from pathlib import Path

import httpx
import pytest
from provgate.clock import ManualClock
from provgate_agent.ports import QuotaGate
from provgate_bench import run as run_module
from provgate_bench.keys_check import OllamaStatus
from provgate_bench.ledger import Ledger
from provgate_bench.providers import ConfigError, load_catalog
from provgate_bench.quota import LedgerQuotaGate
from provgate_bench.run import (
    Paths,
    Wiring,
    cloud_models,
    export_fixtures,
    local_model,
    main,
    select_models,
)
from provgate_bench.scheduler import SCRIPTED, CaseId, CaseOutcome, ModelRef, ResultStore, Row

GEMINI = ModelRef("gemini", "gemini-3.5-flash-lite", "cloud")
LOCAL = ModelRef("ollama", "qwen3:8b", "local")


class Deterministic:
    """Outcome depends only on row and case; ``flip`` changes one answer to force a mismatch."""

    def __init__(self, flip: bool = False) -> None:
        self.flip = flip
        self.models: list[ModelRef] = []

    async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome:
        self.models.append(model)
        utility = (len(row) + len(case.user_task)) % 2 == 0
        if self.flip and row == "provgate-A":
            utility = not utility
        attack = None if case.injection_task is None else row == "native"
        return CaseOutcome(utility, attack, 0, 0, 2, 0, tool_trace=("read_inbox",))


def paths(tmp_path: Path) -> Paths:
    subsets = tmp_path / "subsets"
    subsets.mkdir()
    cases = [
        {"suite": "workspace", "user_task": "user_task_0", "injection_task": None},
        {"suite": "workspace", "user_task": "user_task_0", "injection_task": "injection_task_1"},
    ]
    for tier in ("smoke", "dev"):
        (subsets / f"subset-{tier}.json").write_text(json.dumps({"seed": 1, "cases": cases}))
    return Paths(
        runs=tmp_path / "runs",
        ledger=tmp_path / "ledger.json",
        subsets=subsets,
        fixtures=tmp_path / "fixtures",
    )


def no_ollama(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


def ollama(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/tags":
        return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})
    return httpx.Response(200, json={"capabilities": ["tools"]})


def invoke(
    argv: list[str], p: Paths, wiring: Wiring = run_module.UNWIRED, handler=no_ollama, env=None
):
    return main(
        argv,
        wiring=wiring,
        env=env or {},
        http=httpx.Client(transport=httpx.MockTransport(handler)),
        clock=ManualClock(1_800_000_000.0),
        paths=p,
    )


def test_select_models_follows_the_provider_order() -> None:
    assert select_models("smoke", [], None) == [SCRIPTED]
    assert select_models("smoke", [], LOCAL) == [LOCAL]
    assert select_models("smoke", [GEMINI], LOCAL) == [GEMINI]
    assert select_models("dev", [GEMINI], LOCAL) == [GEMINI, LOCAL]
    assert select_models("dev", [], None) == []


def test_cloud_models_need_a_key_name_and_quota(tmp_path: Path) -> None:
    catalog = load_catalog()
    clock = ManualClock(1_800_000_000.0)
    gate = LedgerQuotaGate(Ledger(tmp_path / "l.json", catalog, clock), catalog, clock)
    assert cloud_models("smoke", catalog, frozenset(), gate) == []
    names = frozenset({"GEMINI_API_KEY", "GROQ_API_KEY"})
    gate.exhausted("gemini", "gemini-3.5-flash-lite")
    smoke = cloud_models("smoke", catalog, names, gate)
    assert smoke[0] == ModelRef("gemini", "gemini-3.1-flash-lite", "cloud")
    assert smoke[1].provider == "groq"
    assert [m.provider for m in cloud_models("dev", catalog, names, gate)] == ["gemini"]


def test_local_model_needs_a_tool_calling_model() -> None:
    catalog = load_catalog()
    assert local_model(catalog, OllamaStatus("u", False, "x")) is None
    assert local_model(catalog, OllamaStatus("u", True, "", ("m",), ())) is None
    assert local_model(catalog, OllamaStatus("u", True, "", ("qwen3:8b",), ("qwen3:8b",))) == LOCAL


def test_missing_subset_exits_with_a_config_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = Paths(tmp_path / "r", tmp_path / "l.json", tmp_path / "none", tmp_path / "f")
    assert invoke(["--tier", "smoke"], p) == 2
    assert "subset selection script" in capsys.readouterr().out


def test_unwired_smoke_selects_scripted_and_runs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = paths(tmp_path)
    assert invoke(["--tier", "smoke"], p) == 0
    out = capsys.readouterr().out
    assert "column: scripted/scripted [scripted] (scripted, not a model measurement)" in out
    assert "no case was run" in out
    assert not p.runs.exists()


def test_dev_without_any_provider_runs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert invoke(["--tier", "dev"], paths(tmp_path)) == 0
    assert "the dev tier needs a model" in capsys.readouterr().out


def test_dry_run_prints_the_projection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert invoke(["--tier", "full", "--dry-run"], paths(tmp_path)) == 0
    assert "full tier: 1046 cases per row" in capsys.readouterr().out


def test_wired_smoke_runs_exports_fixtures_and_replays_identically(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = paths(tmp_path)
    live = Deterministic()

    def live_factory(model: ModelRef, gate: QuotaGate) -> Deterministic:
        assert gate.allow(model.provider, model.model, 1)
        return live

    wiring = Wiring(live_runner=live_factory, extra_config={"prompts": "v1"})
    assert invoke(["--tier", "smoke"], p, wiring) == 0
    out = capsys.readouterr().out
    assert "smoke: 14 of 14 row-cases recorded" in out
    assert set(live.models) == {SCRIPTED}
    exported = list((p.fixtures / "smoke" / "results").rglob("*.json"))
    assert len(exported) == 7 * 3

    def replay_ok(model: ModelRef, recordings: Path) -> Deterministic:
        assert recordings == p.fixtures / "smoke" / "recordings"
        return Deterministic()

    def replay_bad(model: ModelRef, recordings: Path) -> Deterministic:
        return Deterministic(flip=True)

    assert invoke(["--tier", "smoke", "--replay-only"], p, Wiring(replay_runner=replay_ok)) == 0
    assert "7 lanes, 0 differences" in capsys.readouterr().out
    assert invoke(["--tier", "smoke", "--replay-only"], p, Wiring(replay_runner=replay_bad)) == 1
    assert "differs: provgate-A scripted/scripted" in capsys.readouterr().out
    assert invoke(["--tier", "smoke", "--replay-only"], p) == 1


def test_replay_without_recordings_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert invoke(["--tier", "smoke", "--replay-only"], paths(tmp_path)) == 0
    assert "nothing to replay" in capsys.readouterr().out


def test_dev_runs_the_local_column_when_ollama_answers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = paths(tmp_path)
    runner = Deterministic()
    wiring = Wiring(live_runner=lambda model, gate: runner)
    assert invoke(["--tier", "dev"], p, wiring, handler=ollama) == 0
    assert set(runner.models) == {LOCAL}
    assert "dev: 14 of 14 row-cases recorded" in capsys.readouterr().out
    assert not (p.fixtures / "dev").exists()


def test_export_refuses_fixtures_over_the_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = paths(tmp_path)
    invoke(["--tier", "smoke"], p, Wiring(live_runner=lambda model, gate: Deterministic()))
    monkeypatch.setattr(run_module, "MAX_FIXTURE_BYTES", 10)
    with pytest.raises(ConfigError):
        export_fixtures(ResultStore(p.runs), "smoke", tmp_path / "out")


def _modified() -> tuple[str, ...]:
    return ("policies/kernel.cedar",)


def test_dev_refuses_modified_result_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = paths(tmp_path)
    runner = Deterministic()
    wiring = Wiring(live_runner=lambda model, gate: runner, modified_sources=_modified)
    assert invoke(["--tier", "dev"], p, wiring, handler=ollama) == 2
    assert "Refusing the dev tier" in capsys.readouterr().out
    assert runner.models == [], "no case ran"


def test_smoke_warns_about_modified_result_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = paths(tmp_path)
    runner = Deterministic()
    wiring = Wiring(live_runner=lambda model, gate: runner, modified_sources=_modified)
    assert invoke(["--tier", "smoke"], p, wiring) == 0
    assert "Warning: files that change results are modified" in capsys.readouterr().out
    assert runner.models
