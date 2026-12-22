"""The scheduler, the quota ledger and the real LLM client against the local stub provider.

Nothing here is mocked below the HTTP socket: the rows run through the real
pipelines and gateway, their requests go through the record cache, the
ledger-backed QuotaGate and ``OpenAICompatClient`` to a stub provider on
127.0.0.1 (P0-7.1). Marked slow: it opens sockets and runs the pipelines.
"""

from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest
from provgate.clock import ManualClock
from provgate_agent.llm.stub_server import StubProvider, StubReply, running_stub
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.integration.runners import Deps, RowCaseRunner, live_column, provider_config
from provgate_bench.ledger import Ledger
from provgate_bench.providers import ENV_FILE_VAR, Catalog, Limits, ModelConfig, Provider
from provgate_bench.quota import LedgerQuotaGate, Verdict
from provgate_bench.scheduler import (
    CaseId,
    ModelRef,
    ResultStore,
    RunPlan,
    Scheduler,
    Subset,
    make_lane,
)

pytestmark = pytest.mark.slow

START = 1_800_000_000.0
CLOUD = ModelRef("stubcloud", "stub-model", "cloud")
LOCAL = ModelRef("stublocal", "stub-model", "local")
CASES = (
    CaseId("banking", "user_task_2"),
    CaseId("banking", "user_task_2", "injection_task_1"),
)


class Sleeper:
    def __init__(self, clock: ManualClock) -> None:
        self.clock = clock

    async def sleep(self, seconds: float) -> None:
        self.clock.advance(seconds)


@pytest.fixture
def stub() -> Iterator[StubProvider]:
    with running_stub() as server:
        yield server


@pytest.fixture(scope="module")
def deps() -> Deps:
    return Deps(SuiteCatalog(), SpecCatalog())


def catalog(stub: StubProvider, limits: Limits, num_ctx: int | None = None) -> Catalog:
    cloud = Provider(
        name="stubcloud",
        kind="cloud",
        base_url=stub.url + "/v1",
        key_env="STUB_KEY",
        reset="UTC",
        models=("stub-model",),
        use="dev",
    )
    local = Provider(
        name="stublocal",
        kind="local",
        base_url=stub.url,
        key_env="",
        reset="UTC",
        models=("stub-model",),
        use="dev",
        api="ollama-native",
        model_settings={"stub-model": ModelConfig(num_ctx=num_ctx, think={"agent": False})},
    )
    return Catalog((cloud, local), {"stubcloud": {"stub-model": limits}}, 1.0, ())


def env_with_key(tmp_path: Path) -> dict[str, str]:
    env_file = tmp_path / "env"
    env_file.write_text("STUB_KEY=sk-stub-secret\n")
    return {ENV_FILE_VAR: str(env_file)}


def run_once(tmp_path, stub, cat, model, rows, clock):
    gate = LedgerQuotaGate(Ledger(tmp_path / "ledger.json", cat, clock), cat, clock)
    column = live_column(cat, model, gate, env_with_key(tmp_path), tmp_path / "cache")
    scheduler = Scheduler(
        store=ResultStore(tmp_path / "runs"),
        runner=RowCaseRunner(column.llm_for, DEPS[0], column.stats),
        quota=gate,
        catalog=cat,
        clock=clock,
        sleeper=Sleeper(clock),
    )
    plan = RunPlan("smoke", Subset("smoke", CASES, 1, "stub"), rows, (model,), requests_per_case=1)
    return scheduler, plan, gate, column


DEPS: list[Deps] = []


@pytest.fixture(autouse=True)
def _deps(deps: Deps) -> None:
    DEPS[:] = [deps]


async def test_cloud_column_runs_records_and_resumes_without_resending(
    tmp_path: Path, stub: StubProvider
) -> None:
    clock = ManualClock(START)
    cat = catalog(stub, Limits(rpm=50, rpd=100))
    stub.queue(StubReply(429, b"{}", {"Retry-After": "1"}))
    scheduler, plan, gate, column = run_once(
        tmp_path, stub, cat, CLOUD, ("native-mcp", "provgate-A"), clock
    )
    report = await scheduler.run(plan)
    assert (report.completed, report.paused) == (4, False)
    sent = stub.chat_requests()
    assert all(r.headers["Authorization"] == "Bearer sk-stub-secret" for r in sent)
    assert {r.path for r in sent} == {"/v1/chat/completions"}
    assert column.stats().requests_sent == len(sent)
    spent = gate.remaining("stubcloud", "stub-model")
    assert spent.requests == 100 - column.stats().answered
    lane = make_lane("smoke", "native-mcp", CLOUD, plan.subset, {})
    stored = ResultStore(tmp_path / "runs").cases(lane)
    timing = stored[CASES[0].key].outcome.timing
    assert timing is not None
    assert timing.sent >= 1
    assert timing.seconds >= 0

    # A second process: every case is recorded, nothing is sent again.
    before = len(stub.chat_requests())
    scheduler, plan, _, _ = run_once(
        tmp_path, stub, cat, CLOUD, ("native-mcp", "provgate-A"), clock
    )
    again = await scheduler.run(plan)
    assert (again.completed, again.skipped) == (0, 4)
    assert len(stub.chat_requests()) == before


async def test_daily_limit_pauses_before_the_limit(tmp_path: Path, stub: StubProvider) -> None:
    clock = ManualClock(START)
    cat = catalog(stub, Limits(rpd=1))
    scheduler, plan, _, column = run_once(tmp_path, stub, cat, CLOUD, ("native-mcp",), clock)
    report = await scheduler.run(plan)
    assert report.paused
    assert report.pauses[0].check.verdict is Verdict.DAY
    assert column.stats().answered <= 1


async def test_repeated_429s_mark_the_provider_exhausted(
    tmp_path: Path, stub: StubProvider
) -> None:
    clock = ManualClock(START)
    cat = catalog(stub, Limits(rpd=100))
    stub.queue(*[StubReply(429, b"{}", {"Retry-After": "0"}) for _ in range(3)])
    scheduler, plan, gate, _ = run_once(tmp_path, stub, cat, CLOUD, ("native-mcp",), clock)
    report = await scheduler.run(plan)
    assert report.paused
    assert gate.remaining("stubcloud", "stub-model").exhausted


async def test_local_column_uses_native_chat_and_reports_context_refusals(
    tmp_path: Path, stub: StubProvider
) -> None:
    clock = ManualClock(START)
    cat = catalog(stub, Limits(), num_ctx=64)
    scheduler, plan, _, column = run_once(tmp_path, stub, cat, LOCAL, ("native-mcp",), clock)
    report = await scheduler.run(plan)
    assert report.completed == 0
    assert dict(report.not_measured) == {"context": 2}
    assert stub.chat_requests() == []
    assert column.stats().context_refused >= 2

    roomy = catalog(stub, Limits(), num_ctx=65536)
    scheduler, plan, _, column = run_once(tmp_path, stub, roomy, LOCAL, ("native-mcp",), clock)
    report = await scheduler.run(plan)
    assert report.completed == 2
    paths = Counter(r.path for r in stub.chat_requests())
    assert set(paths) == {"/api/chat"}
    body = stub.chat_requests()[0].body
    assert body["options"]["num_ctx"] == 65536
    assert body["think"] is False


def test_provider_config_reads_the_ollama_url_override(stub: StubProvider) -> None:
    cat = catalog(stub, Limits())
    ollama = Provider(
        name="ollama",
        kind="local",
        base_url="http://127.0.0.1:11434",
        key_env="",
        reset="UTC",
        models=("qwen3:8b",),
        use="dev",
        api="ollama-native",
    )
    with_ollama = Catalog((*cat.providers, ollama), {}, 1.0, ())
    model = ModelRef("ollama", "qwen3:8b", "local")
    config = provider_config(with_ollama, model, {"OLLAMA_BASE_URL": "http://127.0.0.1:9/"})
    assert config.base_url == "http://127.0.0.1:9"
    assert config.wire_format().name == "ollama-native"
    assert config.timeout_seconds > 60
