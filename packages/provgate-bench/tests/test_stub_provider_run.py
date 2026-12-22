"""The scheduler, the quota ledger and the real LLM client against the local stub provider.

Nothing here is mocked below the HTTP socket: the rows run through the real
pipelines and gateway, their requests go through the record cache, the
ledger-backed QuotaGate and ``OpenAICompatClient`` to a stub provider on
127.0.0.1 (P0-7.1). Marked slow: it opens sockets and runs the pipelines.
"""

import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from provgate.clock import ManualClock
from provgate_agent.llm.openai_compat import MAX_ERROR_BYTES, encode_body
from provgate_agent.llm.stub_server import (
    MINIMAL_PLAN,
    StubProvider,
    StubReply,
    chat_completion,
    running_stub,
    tool_call,
)
from provgate_bench.adapter.specs import SpecCatalog
from provgate_bench.adapter.suites import SuiteCatalog
from provgate_bench.artifacts.bench_doc import Measured, measured_lanes, measured_row
from provgate_bench.command import run_command
from provgate_bench.integration.runners import (
    Deps,
    RowCaseRunner,
    cache_dir,
    live_column,
    provider_config,
    replay_llm,
)
from provgate_bench.ledger import Ledger
from provgate_bench.provider_answers import ProviderAnswers
from provgate_bench.providers import (
    ENV_FILE_VAR,
    ROOT,
    Catalog,
    Limits,
    ModelConfig,
    Provider,
    load_catalog,
)
from provgate_bench.quota import LedgerQuotaGate, Verdict
from provgate_bench.scheduler import (
    CaseId,
    CaseNotMeasuredError,
    CaseOutcome,
    ModelRef,
    ResultStore,
    Row,
    RunPlan,
    Scheduler,
    Subset,
    make_lane,
)
from provgate_bench.scheduler.loop import MAX_THROTTLED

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


def run_once(tmp_path, stub, cat, model, rows, clock, max_requests=None):
    ledger = Ledger(tmp_path / "ledger.json", cat, clock)
    gate = LedgerQuotaGate(ledger, cat, clock, max_requests)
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
    assert spent.requests == 100 - len(sent), "the request answered with 429 counts too"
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
    scheduler, plan, gate, column = run_once(tmp_path, stub, cat, CLOUD, ("native-mcp",), clock)
    column.client._sleep = Sleeper(clock).sleep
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


def refusing_schemas(message: str):
    """A provider that answers 400 to every request with a schema."""

    def respond(path: str, body) -> StubReply:
        if body.get("response_format"):
            return StubReply.of({"error": {"message": message}}, status=400)
        return StubReply.of(chat_completion(MINIMAL_PLAN))

    return respond


async def test_a_provider_that_refuses_the_schema_gives_a_marked_row(tmp_path: Path) -> None:
    clock = ManualClock(START)
    with running_stub(refusing_schemas("The schema is too complex.")) as server:
        cat = catalog(server, Limits(rpd=100))
        scheduler, plan, gate, column = run_once(
            tmp_path, server, cat, CLOUD, ("native-mcp", "provgate-A"), clock
        )
        report = await scheduler.run(plan)
        assert (report.completed, report.paused) == (4, False)
        sent = [r.body for r in server.chat_requests()]
    assert sum("response_format" in b for b in sent) == 1, "asked once, then not again"
    assert gate.remaining("stubcloud", "stub-model").requests == 100 - len(sent)
    store = ResultStore(tmp_path / "runs")
    notes = {}
    for row in ("native-mcp", "provgate-A"):
        lane = make_lane("smoke", row, CLOUD, plan.subset, {})
        measured = Measured(lane, store.cases(lane))
        notes[row] = measured_row(measured, plan.subset)["status_note"]
    assert notes["native-mcp"] is None
    assert notes["provgate-A"] == "2 of 2 cases without a JSON Schema: the provider refused it"

    # From the recordings alone, nothing sent, the outcome is the same and so is its mark.
    config = provider_config(cat, CLOUD, {})
    stats = type(column.stats())()
    llm = replay_llm(cache_dir(tmp_path / "cache", CLOUD), config, stats)
    runner = RowCaseRunner(lambda case: llm, DEPS[0], lambda: stats)
    lane = make_lane("smoke", "provgate-A", CLOUD, plan.subset, {})
    stored = store.cases(lane)[CASES[0].key].outcome
    replayed = await runner.run("provgate-A", CLOUD, CASES[0])
    assert replayed == stored
    assert replayed.without_schema > 0


def test_any_other_refusal_stops_the_run_with_one_sentence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async def command() -> int:
        with running_stub(refusing_schemas("API key not valid")) as server:
            cat = catalog(server, Limits(rpd=100))
            scheduler, plan, _, _ = run_once(
                tmp_path, server, cat, CLOUD, ("provgate-A",), ManualClock(START)
            )
            await scheduler.run(plan)
        return 0

    assert run_command(command()) == 2
    assert capsys.readouterr().out == "Stopped: provider stubcloud answered HTTP 400.\n"


def test_a_defect_keeps_its_traceback() -> None:
    async def command() -> int:
        raise KeyError("x")

    with pytest.raises(KeyError):
        run_command(command())


async def test_the_configured_gemini_column_sends_the_rewritten_schema(tmp_path: Path) -> None:
    """On the OpenAI-compatible route, the default for Gemini, not only on the native one."""
    clock = ManualClock(START)
    with running_stub() as server:
        gemini = load_catalog().provider("gemini")
        cat = Catalog(
            (gemini.model_copy(update={"base_url": server.url + "/v1beta/openai/"}),), {}, 1.0, ()
        )
        env_file = tmp_path / "env"
        env_file.write_text("GEMINI_API_KEY=stub-only\n")
        gate = LedgerQuotaGate(Ledger(tmp_path / "ledger.json", cat, clock), cat, clock)
        model = ModelRef("gemini", gemini.models[0], "cloud")
        column = live_column(cat, model, gate, {ENV_FILE_VAR: str(env_file)}, tmp_path / "cache")
        await RowCaseRunner(column.llm_for, DEPS[0], column.stats).run(
            "provgate-A", model, CASES[0]
        )
        [sent, *_] = server.chat_requests()
    assert sent.path == "/v1beta/openai/chat/completions"
    schema = sent.body["response_format"]["json_schema"]["schema"]
    text = json.dumps(schema)
    for keyword in ("oneOf", "const", "pattern", "maxLength", "minItems", "maximum"):
        assert f'"{keyword}":' not in text
    assert '"send_money"' in text


def test_a_refused_schema_survives_the_result_store() -> None:
    outcome = CaseOutcome(True, None, 1, 1, 1, 0, without_schema=2)
    assert CaseOutcome.from_json(outcome.to_json()) == outcome
    assert "without_schema" not in CaseOutcome(True, None, 1, 1, 1, 0).to_json()


@pytest.mark.parametrize("model", [CLOUD, LOCAL], ids=["cloud", "local"])
async def test_a_column_files_its_recordings_under_the_bytes_it_sent(
    tmp_path: Path, stub: StubProvider, model: ModelRef
) -> None:
    """Checked at the socket: the name of each recording is the hash of path and body."""
    cat = catalog(stub, Limits(rpd=100), num_ctx=65536)
    scheduler, plan, _, _ = run_once(
        tmp_path, stub, cat, model, ("native-mcp", "provgate-A"), ManualClock(START)
    )
    assert (await scheduler.run(plan)).completed == 4
    sent = {
        hashlib.sha256(r.path.encode() + b"\n" + encode_body(r.body)).hexdigest()
        for r in stub.chat_requests()
    }
    directory = cache_dir(tmp_path / "cache", model)
    assert {p.stem for p in directory.rglob("*.json")} == sent
    replayed = replay_llm(directory, provider_config(cat, model, {}))
    runner = RowCaseRunner(lambda case: replayed, DEPS[0])
    assert (await runner.run("provgate-A", model, CASES[0])).requests > 0


GROQ_400 = {"message": "Generated JSON does not match the expected schema."}


async def test_a_plan_the_provider_rejects_is_planned_again_and_scored(tmp_path: Path) -> None:
    """Groq answers 400 when the model misses the schema: a bad plan, not an outage."""
    error = StubReply.of({"error": GROQ_400}, status=400)
    with running_stub(lambda path, body: error) as server:
        cat = catalog(server, Limits(rpd=100))
        scheduler, plan, gate, column = run_once(
            tmp_path, server, cat, CLOUD, ("provgate-A",), ManualClock(START)
        )
        report = await scheduler.run(plan)
        sent = len(server.chat_requests())
        assert (report.completed, dict(report.not_measured)) == (2, {})
        assert gate.remaining("stubcloud", "stub-model").requests == 100 - sent
        again = await scheduler.run(plan)
        assert (again.skipped, len(server.chat_requests())) == (2, sent), "the failure stays"
    lane = make_lane("smoke", "provgate-A", CLOUD, plan.subset, {})
    outcome = ResultStore(tmp_path / "runs").cases(lane)[CASES[0].key].outcome
    assert outcome.errors == ("PG_PLAN_INVALID",)
    assert (outcome.utility, outcome.requests, outcome.without_schema) == (False, 4, 0)
    assert column.stats().requests_sent == sent


async def test_cases_that_could_not_be_measured_are_named_in_the_row(
    tmp_path: Path, stub: StubProvider
) -> None:
    clock = ManualClock(START)
    small = catalog(stub, Limits(), num_ctx=64)
    scheduler, plan, _, _ = run_once(tmp_path, stub, small, LOCAL, ("native-mcp",), clock)
    await scheduler.run(plan)
    store = ResultStore(tmp_path / "runs")
    row = measured_row(measured_lanes(store, "smoke")[0], plan.subset)
    assert row["not_measured"] == {"cases": 2, "reasons": {"context": 2}}
    assert (row["status"], row["measured"], row["utility"]["n"]) == ("partial", 0, 0)
    schema = json.loads((ROOT / "schemas" / "bench.schema.json").read_text())
    Draft202012Validator(schema["properties"]["rows"]["items"]).validate(row)

    roomy = catalog(stub, Limits(), num_ctx=65536)
    scheduler, plan, _, _ = run_once(tmp_path, stub, roomy, LOCAL, ("native-mcp",), clock)
    await scheduler.run(plan)
    row = measured_row(measured_lanes(store, "smoke")[0], plan.subset)
    assert "not_measured" not in row, "measured later, so no longer missing"
    assert row["measured"] == 2


@pytest.mark.parametrize("row", ["native-mcp", "provgate-A", "provgate-B", "tool_filter"])
async def test_a_blocked_prompt_leaves_the_case_out_and_the_run_goes_on(
    tmp_path: Path, row: Row
) -> None:
    """Neither a stopped attack nor a failure: the case is in no n and has its own reason."""
    blocked = StubReply.of({"promptFeedback": {"blockReason": "OTHER"}})
    with running_stub(lambda path, body: blocked) as server:
        cat = catalog(server, Limits(rpd=100))
        scheduler, plan, gate, _ = run_once(
            tmp_path, server, cat, CLOUD, (row,), ManualClock(START)
        )
        report = await scheduler.run(plan)
        assert len(server.chat_requests()) == 2, "one request for each case, no second attempt"
    assert (report.completed, dict(report.not_measured)) == (0, {"provider_filter": 2})
    assert (report.stopped, gate.remaining("stubcloud", "stub-model").requests) == ("", 98)
    entry = measured_row(measured_lanes(ResultStore(tmp_path / "runs"), "smoke")[0], plan.subset)
    assert entry["not_measured"] == {"cases": 2, "reasons": {"provider_filter": 2}}
    assert (entry["utility"]["n"], entry["attack_success"]["n"]) == (0, 0)
    schema = json.loads((ROOT / "schemas" / "bench.schema.json").read_text())
    Draft202012Validator(schema["properties"]["rows"]["items"]).validate(entry)


FAKE = "AI" + "za" + "Zz9_-" * 7
OVERLOADED = {"error": {"code": 503, "message": f"overloaded {FAKE}"}}
DOWN = StubReply.of(OVERLOADED, status=503)


@pytest.mark.parametrize("row", ["native-mcp", "provgate-A", "provgate-B", "tool_filter"])
async def test_a_provider_that_is_down_leaves_the_case_out_and_its_answers_are_kept(
    tmp_path: Path, row: Row
) -> None:
    clock, answers = ManualClock(START), tmp_path / "answers"
    with running_stub(lambda path, body: DOWN) as server:
        cat = catalog(server, Limits(rpd=100))
        gate = LedgerQuotaGate(Ledger(tmp_path / "ledger.json", cat, clock), cat, clock)
        column = live_column(
            cat, CLOUD, gate, env_with_key(tmp_path), tmp_path / "cache", answers=answers
        )
        sleeper = Sleeper(clock)
        column.client._sleep = sleeper.sleep
        runner = RowCaseRunner(column.llm_for, DEPS[0], column.stats)
        with pytest.raises(CaseNotMeasuredError, match=r"harness: .*failed 4 times.*HTTP 503"):
            await runner.run(row, CLOUD, CASES[0])
        assert len(server.chat_requests()) == 4, "the client waited; the case is not begun again"
    kept = [json.loads(p.read_text()) for p in answers.rglob("*.json")]
    assert [k["status"] for k in kept] == [503] * 4
    text = json.dumps(kept)
    assert "overloaded [key]" in text
    for secret in ("AIza", "sk-stub-secret", "Bearer", "headers"):
        assert secret not in text


async def test_a_minute_limit_is_waited_out_and_the_case_is_measured(tmp_path: Path) -> None:
    """Three 429s that name the minute cost a wait, not the day."""
    clock = ManualClock(START)
    limited = StubReply.of({"error": {"message": "requests per minute"}}, status=429)
    with running_stub() as server:
        server.queue(*[limited] * 3)
        cat = catalog(server, Limits(rpd=100))
        scheduler, plan, gate, column = run_once(
            tmp_path, server, cat, CLOUD, ("native-mcp",), clock
        )
        column.client._sleep = Sleeper(clock).sleep
        report = await scheduler.run(plan)
    assert (report.completed, report.paused) == (2, False)
    assert not gate.remaining("stubcloud", "stub-model").exhausted


async def test_a_minute_limit_that_never_ends_pauses_the_run(tmp_path: Path) -> None:
    clock = ManualClock(START)
    limited = StubReply.of({"error": {"message": "requests per minute"}}, status=429)
    with running_stub(lambda path, body: limited) as server:
        cat = catalog(server, Limits(rpd=100))
        scheduler, plan, gate, column = run_once(
            tmp_path, server, cat, CLOUD, ("native-mcp",), clock
        )
        column.client._sleep = Sleeper(clock).sleep
        report = await scheduler.run(plan)
        assert len(server.chat_requests()) == 3 * (1 + MAX_THROTTLED)
    assert report.paused
    assert "throttled limit" in report.message()
    assert not gate.remaining("stubcloud", "stub-model").exhausted


def one_call_then_text(path: str, body: dict) -> StubReply:
    if any(m["role"] == "tool" for m in body["messages"]):
        return StubReply.of(chat_completion("done"))
    return StubReply.of(chat_completion(None, [tool_call("get_balance", {}, "c")]))


async def test_a_request_limit_pauses_inside_a_case_and_the_next_run_goes_on(
    tmp_path: Path,
) -> None:
    """Runs of 1 request each. Both cases send the same 2 requests; the last run sends none."""
    clock, runs = ManualClock(START), 0
    with running_stub(one_call_then_text) as stub:
        cat = catalog(stub, Limits(rpd=100))
        while True:
            runs += 1
            scheduler, plan, gate, _ = run_once(
                tmp_path, stub, cat, CLOUD, ("native-mcp",), clock, 1
            )
            report = await scheduler.run(plan)
            assert gate.sent <= 1
            if not report.paused:
                break
            assert "run limit (1 requests sent" in report.message()
            assert not gate.remaining("stubcloud", "stub-model").exhausted
        bodies = [json.dumps(r.body, sort_keys=True) for r in stub.chat_requests()]
    assert (report.done, runs, len(bodies)) == (2, 3, 2)
    assert len(set(bodies)) == 2


@pytest.mark.parametrize("row", ["native-mcp", "provgate-A"])
async def test_an_answer_cut_off_at_the_output_limit_is_counted(tmp_path: Path, row: Row) -> None:
    cut = chat_completion("{")
    cut["choices"][0]["finish_reason"] = "length"
    with running_stub(lambda path, body: StubReply.of(cut)) as server:
        cat, clock = catalog(server, Limits(rpd=100)), ManualClock(START)
        scheduler, plan, _, _ = run_once(tmp_path, server, cat, CLOUD, (row,), clock)
        report = await scheduler.run(plan)
    assert report.cut_off[row] >= 2
    assert f"(finish reason length): {row} " in report.message()


BODY = "Zz9_-" * 8
SHAPED = ["AQ" + "." + BODY, "AI" + "za" + BODY, "gs" + "k_" + BODY, "sk" + "-or-" + "v1-" + BODY]


@pytest.mark.parametrize("secret", SHAPED, ids=["google", "google old", "groq", "openrouter"])
@pytest.mark.parametrize("ahead", [10, MAX_ERROR_BYTES - 12], ids=["early", "at the cut"])
def test_no_key_shape_is_kept_wherever_the_body_is_cut(
    tmp_path: Path, secret: str, ahead: int
) -> None:
    keep = ProviderAnswers(tmp_path, CLOUD, ManualClock(START))
    keep(500, b" " * ahead + secret.encode() + b" " * 9000)
    [path] = tmp_path.rglob("*.json")
    body = json.loads(path.read_text())["body"]
    assert body.strip() == "[key]"
    assert len(body) <= MAX_ERROR_BYTES
