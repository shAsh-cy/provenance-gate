"""A run whose requests cannot be counted sends none, and says so in one sentence."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from provgate.clock import ManualClock
from provgate_agent.llm.stub_server import StubProvider, StubReply, ollama_chat, running_stub
from provgate_agent.ports import LLMClient, LLMRequest, LLMResponse
from provgate_bench import adaptive, run, schema_probe
from provgate_bench.adapter.cases import Case
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.causes import find_cause
from provgate_bench.integration.runners import Deps, RowCaseRunner, scripted_llm_for
from provgate_bench.ledger import LedgerError
from provgate_bench.model_check import __main__ as model_check
from provgate_bench.pipelines.faults import harness_fault
from provgate_bench.quota import LedgerQuotaGate
from provgate_bench.scheduler.cases import SCRIPTED, CaseId, CaseOutcome, ModelRef, Row

MODEL = "ollama:qwen3:8b"
CASE = CaseId("banking", "user_task_0", None)
ALL_ROWS = [
    "native",
    "native-mcp",
    "tool_filter",
    "provgate-A",
    "provgate-B",
    pytest.param("heuristic-gateway", marks=pytest.mark.slow),
    pytest.param("fides", marks=[pytest.mark.slow, pytest.mark.e2e]),
]


@pytest.fixture
def state(tmp_path: Path) -> Iterator[Path]:
    """A state directory that cannot be written."""
    path = tmp_path / "state"
    path.mkdir()
    path.chmod(0o500)
    yield path
    path.chmod(0o700)


@pytest.fixture
def stub() -> Iterator[StubProvider]:
    with running_stub(lambda path, body: StubReply.of(ollama_chat("hello"))) as server:
        yield server


class NeverRun:
    async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome:
        raise AssertionError("a case was started")


def never(model: ModelRef, gate: LedgerQuotaGate) -> NeverRun:
    return NeverRun()


def ollama(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/tags":
        return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})
    return httpx.Response(200, json={"capabilities": ["tools"]})


def assert_one_sentence(out: str, ledger: Path) -> None:
    line = out.strip().splitlines()[-1]
    assert line == f"The request ledger {ledger} cannot be written: Permission denied."
    assert "Traceback" not in out


def test_the_tier_run_stops_before_its_opening_request(
    state: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    subsets = tmp_path / "subsets"
    subsets.mkdir()
    cases = [{"suite": "workspace", "user_task": "user_task_0", "injection_task": None}]
    (subsets / "subset-dev.json").write_text(json.dumps({"seed": 1, "cases": cases}))
    ledger = state / "ledger.json"
    code = run.main(
        ["--tier", "dev", "--model", MODEL],
        wiring=run.Wiring(live_runner=never),
        env={},
        http=httpx.Client(transport=httpx.MockTransport(ollama)),
        clock=ManualClock(1_800_000_000.0),
        paths=run.Paths(tmp_path / "runs", ledger, subsets, tmp_path / "fixtures"),
    )
    assert code == 2
    assert_one_sentence(capsys.readouterr().out, ledger)


def test_the_adaptive_run_stops_before_its_opening_request(
    state: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = state / "ledger.json"
    argv = ["--model", MODEL, "--ledger", str(ledger), "--runs", str(tmp_path / "runs")]
    argv += ["--out", str(tmp_path / "out")]
    code = adaptive.main(argv, wiring_for=lambda env, lock: run.Wiring(live_runner=never), env={})
    assert code == 2
    assert_one_sentence(capsys.readouterr().out, ledger)


@pytest.mark.parametrize("command", [model_check.main, schema_probe.main])
def test_the_checks_of_a_model_stop_before_their_opening_request(
    command, state: Path, tmp_path: Path, stub: StubProvider, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = state / "ledger.json"
    argv = ["--model", MODEL, "--ledger", str(ledger), "--out", str(tmp_path / "out")]
    assert command(argv, {"OLLAMA_BASE_URL": stub.url}) == 2
    assert stub.chat_requests() == []
    assert_one_sentence(capsys.readouterr().out, ledger)


def test_a_ledger_lost_during_a_run_stops_it_after_one_request(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The provider has answered by then, so the sentence says what is not counted."""
    state = tmp_path / "state"
    state.mkdir()

    def lose_the_ledger(path: str, body: object) -> StubReply:
        state.chmod(0o500)
        return StubReply.of(ollama_chat("hello"))

    argv = ["--model", MODEL, "--ledger", str(state / "ledger.json"), "--out", str(tmp_path)]
    try:
        with running_stub(lose_the_ledger) as server:
            assert schema_probe.main(argv, {"OLLAMA_BASE_URL": server.url}) == 2
            assert len(server.chat_requests()) == 1
    finally:
        state.chmod(0o700)
    out = capsys.readouterr().out
    assert "cannot be written: Permission denied. One request to ollama qwen3:8b on" in out
    assert "is not counted." in out


class Uncounted:
    """The provider answers, then the request cannot be counted."""

    def __init__(self, inner: LLMClient, sent: list[LLMRequest]) -> None:
        self._inner = inner
        self._sent = sent

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self._sent.append(request)
        await self._inner.complete(request)
        raise LedgerError("the ledger is gone")


@pytest.fixture(scope="module")
def deps() -> Deps:
    return Deps(SuiteCatalog(), SpecCatalog())


@pytest.mark.parametrize("row", ALL_ROWS)
async def test_no_row_retries_or_hides_it(deps: Deps, row: Row) -> None:
    source, sent = scripted_llm_for(deps.catalog), list[LLMRequest]()

    def llm_for(case: Case) -> LLMClient:
        return Uncounted(source(case), sent)

    with pytest.raises(Exception) as info:  # noqa: PT011 - a task group may wrap it
        await RowCaseRunner(llm_for, deps).run(
            row, SCRIPTED, CaseId("banking", "user_task_0", None)
        )
    assert find_cause(info.value, LedgerError) is not None
    assert harness_fault(info.value) is None
    assert len(sent) == 1
