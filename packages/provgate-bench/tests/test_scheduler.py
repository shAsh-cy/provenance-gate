"""Resume verification for the scheduler, end to end with a scripted CaseRunner.

The runner below sends its requests the way the real pipelines do: through a
record cache keyed by ``LLMRequest.canonical_hash()`` (a recorded request is
served from the cache and never sent) and through the QuotaGate (a refused
request raises). Every sent request is logged so the tests can assert that no
request is ever sent twice across a stop and a resume.
"""

import dataclasses
import json
import shutil
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

import pytest
from provgate.clock import ManualClock
from provgate_agent.ports import LLMMessage, LLMRequest, Usage
from provgate_bench.ledger import Ledger
from provgate_bench.providers import ROOT, Catalog, Limits, Provider
from provgate_bench.quota import LedgerQuotaGate, Verdict
from provgate_bench.scheduler import (
    ROWS,
    RUN_ORDER,
    UTILITY_ONLY,
    CaseFailedError,
    CaseId,
    CaseNotMeasuredError,
    CaseOutcome,
    ModelRef,
    ResultStore,
    Row,
    RunPlan,
    Scheduler,
    Subset,
    SubsetError,
    agentdojo_digest,
    lane_for,
    load_subset,
    make_lane,
    run_order,
    status,
    subset_path,
)
from provgate_bench.scheduler.cases import SUBSET_DIR
from provgate_bench.scheduler.loop import MAX_NOT_MEASURED

START = 1_799_996_400.0  # 2027-01-14 23:00 in Los Angeles; the quota day ends in an hour
MODEL = ModelRef("cloud", "m", "cloud")


class Killed(BaseException):
    """Simulates the process being killed mid-case (not an Exception, so nothing catches it)."""


class QuotaRefusedError(RuntimeError):
    pass


@dataclass
class World:
    """Everything that survives a process restart: files on disk and the clock."""

    root: Path
    clock: ManualClock = field(default_factory=lambda: ManualClock(START))
    cache: dict[str, int] = field(default_factory=dict)
    """The record cache: request hash -> recorded output tokens. Persisted by reference."""
    sent: list[str] = field(default_factory=list)
    """Hashes of requests actually sent to the provider, in order, across every run."""


class ScriptedRunner:
    """Three to five requests per case, depending on the row and case."""

    def __init__(self, world: World, gate: LedgerQuotaGate, kill_after_sends: int | None = None):
        self._world = world
        self._gate = gate
        self._kill_after = kill_after_sends
        self.calls: list[tuple[Row, str]] = []

    async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome:
        self.calls.append((row, case.key))
        count = 3 + (len(row) + len(case.key)) % 3
        tokens_out = 0
        for step in range(count):
            tokens_out += self._complete(model, f"{row}|{case.key}|{step}")
        return CaseOutcome(
            utility=(len(case.key) + ROWS.index(row)) % 2 == 0,
            attack_success=None if not case.attacked else row in ("native", "native-mcp"),
            input_tokens=100 * count,
            output_tokens=tokens_out,
            requests=count,
            approvals_needed=1 if row == "provgate-B" and case.attacked else 0,
        )

    def _complete(self, model: ModelRef, prompt: str) -> int:
        request = LLMRequest(model.model, (LLMMessage("user", prompt),), "agent")
        key = request.canonical_hash()
        if key in self._world.cache:
            return self._world.cache[key]
        if not self._gate.allow(model.provider, model.model, 110):
            raise QuotaRefusedError(key)
        if self._kill_after is not None and len(self._world.sent) >= self._kill_after:
            raise Killed
        self._world.sent.append(key)
        self._gate.record(model.provider, model.model, Usage(100, 10))
        self._world.cache[key] = 10
        return 10


class AdvancingSleeper:
    def __init__(self, clock: ManualClock) -> None:
        self.clock = clock
        self.slept: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.clock.advance(seconds)


def catalog(limits: Limits) -> Catalog:
    provider = Provider(
        name="cloud",
        kind="cloud",
        base_url="https://cloud.invalid/v1",
        key_env="CLOUD_KEY",
        reset="America/Los_Angeles",
        models=("m",),
        use="dev",
    )
    return Catalog((provider,), {"cloud": {"m": limits}}, 1.0, ())


def subset(n_user: int = 4) -> Subset:
    cases = []
    for u in range(n_user):
        cases.append(CaseId("workspace", f"user_task_{u}"))
        cases.append(CaseId("workspace", f"user_task_{u}", "injection_task_0"))
    return Subset("dev", tuple(cases), 7, "test-hash")


def plan(
    rows: tuple[Row, ...] = ROWS, n_user: int = 4, utility_only_rows: frozenset[Row] = frozenset()
) -> RunPlan:
    return RunPlan(
        tier="dev",
        subset=subset(n_user),
        rows=rows,
        models=(MODEL,),
        requests_per_case=4,
        tokens_per_request=110,
        utility_only_rows=utility_only_rows,
    )


def process(world: World, limits: Limits, kill_after: int | None = None):
    """A fresh process: ledger and store reloaded from disk; the cache and clock carried over."""
    cat = catalog(limits)
    gate = LedgerQuotaGate(Ledger(world.root / "ledger.json", cat, world.clock), cat, world.clock)
    runner = ScriptedRunner(world, gate, kill_after)
    sleeper = AdvancingSleeper(world.clock)
    scheduler = Scheduler(
        store=ResultStore(world.root / "runs"),
        runner=runner,
        quota=gate,
        catalog=cat,
        clock=world.clock,
        sleeper=sleeper,
    )
    return scheduler, runner, gate, sleeper


def stored_keys(world: World, p: RunPlan) -> dict[str, set[str]]:
    store = ResultStore(world.root / "runs")
    out = {}
    for row in p.rows:
        lane = make_lane(p.tier, row, MODEL, p.subset, p.extra_config)
        out[row] = set(store.cases(lane))
    return out


@pytest.mark.slow
async def test_full_run_completes_each_row_in_subset_order_before_the_next(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    scheduler, runner, _, _ = process(world, Limits())
    p = plan()
    report = await scheduler.run(p)
    assert (report.completed, report.skipped, report.paused) == (56, 0, False)
    assert report.message().endswith("Complete.")
    expected = [(row, case.key) for row in ROWS for case in p.subset.cases]
    assert runner.calls == expected
    assert all(len(keys) == 8 for keys in stored_keys(world, p).values())


async def test_run_order_and_utility_only_rows(tmp_path: Path) -> None:
    assert run_order(ROWS) == RUN_ORDER
    assert RUN_ORDER[0] == "native-mcp"
    assert RUN_ORDER[-1] == "native"
    world = World(tmp_path)
    scheduler, runner, _, _ = process(world, Limits())
    p = dataclasses.replace(
        plan(rows=run_order(("native", "provgate-A", "native-mcp")), n_user=2),
        utility_only_rows=UTILITY_ONLY,
    )
    assert p.planned == 4 + 4 + 2
    report = await scheduler.run(p)
    assert report.completed == 10
    rows_in_order = [row for row, _ in runner.calls]
    assert rows_in_order == ["native-mcp"] * 4 + ["provgate-A"] * 4 + ["native"] * 2
    assert all("injection" not in key for row, key in runner.calls if row == "native")


async def test_unmeasured_cases_are_counted_not_stored(tmp_path: Path) -> None:
    class OverContext:
        def __init__(self) -> None:
            self.calls = 0

        async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome:
            self.calls += 1
            if case.attacked:
                raise CaseNotMeasuredError("context", case.key)
            return CaseOutcome(True, None, 1, 1, 1, 0)

    world = World(tmp_path)
    _, _, gate, sleeper = process(world, Limits())
    runner = OverContext()
    scheduler = Scheduler(
        store=ResultStore(tmp_path / "runs"),
        runner=runner,
        quota=gate,
        catalog=catalog(Limits()),
        clock=world.clock,
        sleeper=sleeper,
    )
    p = plan(rows=("native-mcp",), n_user=2)
    report = await scheduler.run(p)
    assert (report.completed, dict(report.not_measured)) == (2, {"context": 2})
    assert "not measured (context): 2 row-cases" in report.message()
    assert not report.message().endswith("Complete.")
    again = await scheduler.run(p)
    assert (again.skipped, again.not_measured) == (2, {"context": 2})
    assert runner.calls == 6


async def test_a_case_the_harness_broke_is_left_out_and_retried_on_resume(tmp_path: Path) -> None:
    class Breaks:
        broken = True

        async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome:
            if case.attacked and self.broken:
                raise CaseNotMeasuredError("harness", f"{row} {case.key}: UpstreamTimeout")
            return CaseOutcome(True, None, 1, 1, 1, 0)

    world = World(tmp_path)
    _, _, gate, sleeper = process(world, Limits())
    runner, store = Breaks(), ResultStore(tmp_path / "runs")
    scheduler = Scheduler(
        store=store,
        runner=runner,
        quota=gate,
        catalog=catalog(Limits()),
        clock=world.clock,
        sleeper=sleeper,
    )
    p = plan(rows=("native-mcp",), n_user=2)
    report = await scheduler.run(p)
    [lane] = store.lanes(p.tier)
    assert (report.completed, dict(report.not_measured)) == (2, {"harness": 2})
    assert len(store.cases(lane)) == 2, "a case that broke has no stored outcome"
    assert report.message().count("UpstreamTimeout") == 2
    runner.broken = False
    again = await scheduler.run(p)
    assert (again.skipped, again.completed, dict(again.not_measured)) == (2, 2, {})
    assert len(store.cases(lane)) == 4


@pytest.mark.slow
async def test_resume_after_a_kill_skips_completed_cases_and_resends_nothing(
    tmp_path: Path,
) -> None:
    """(a) A run stops partway, then resumes: completed cases skipped, zero requests re-sent."""
    world = World(tmp_path)
    p = plan()
    scheduler, _, _, _ = process(world, Limits(), kill_after=50)
    with pytest.raises(Killed):
        await scheduler.run(p)
    sent_before = list(world.sent)
    done_before = sum(len(k) for k in stored_keys(world, p).values())
    assert len(sent_before) == 50
    assert 0 < done_before < 56

    scheduler, runner, _, _ = process(world, Limits())
    report = await scheduler.run(p)

    assert report.skipped == done_before
    assert report.completed == 56 - done_before
    assert not report.paused
    resent = Counter(world.sent)
    assert [h for h, n in resent.items() if n > 1] == []
    assert world.sent[:50] == sent_before
    completed_before = {(row, key) for row, keys in stored_keys(world, p).items() for key in keys}
    assert len(completed_before) == 56
    assert len(runner.calls) == 56 - done_before
    # The interrupted case ran again with its recorded requests served from the cache.
    assert len(world.sent) == len(world.cache)


@pytest.mark.slow
async def test_quota_limit_pauses_cleanly_then_continues_next_quota_day(tmp_path: Path) -> None:
    """(b) The daily limit is reached, the run stops with state saved, and continues after reset."""
    world = World(tmp_path)
    p = plan()
    limits = Limits(rpd=60)
    scheduler, _, gate, _ = process(world, limits)

    report = await scheduler.run(p)
    assert report.paused
    pause = report.pauses[0]
    assert pause.check.verdict is Verdict.DAY
    assert "2027-01-15 00:00 America/Los_Angeles" in pause.zone_note
    assert "Paused, resume with make bench-dev." in report.message()
    spent = gate.remaining("cloud", "m")
    assert spent.requests is not None
    assert spent.requests >= 0
    assert len(world.sent) <= 60
    ledger = json.loads((tmp_path / "ledger.json").read_text())
    assert ledger["spend"]["cloud"]["m"]["2027-01-14"]["requests"] == len(world.sent)
    done_day_one = report.completed

    # Same quota day: nothing is sent, nothing is run.
    scheduler, _, _, _ = process(world, limits)
    sent_before = len(world.sent)
    again = await scheduler.run(p)
    assert again.paused
    assert again.completed == 0
    assert len(world.sent) == sent_before

    # Midnight in Los Angeles: the run continues where it stopped.
    world.clock.advance(3600)
    days = 0
    while True:
        scheduler, _, _, _ = process(world, limits)
        report = await scheduler.run(p)
        days += 1
        if not report.paused:
            break
        world.clock.advance(86_400)
    assert report.done == 56
    assert 0 < done_day_one < 56
    assert [h for h, n in Counter(world.sent).items() if n > 1] == []
    assert len(world.sent) == len(world.cache)
    per_day = json.loads((tmp_path / "ledger.json").read_text())["spend"]["cloud"]["m"]
    assert all(day["requests"] <= 60 for day in per_day.values())
    assert days >= 2


async def test_minute_limit_waits_instead_of_pausing(tmp_path: Path) -> None:
    world = World(tmp_path)
    p = plan(rows=("native", "provgate-A"), n_user=2)
    scheduler, _, _, sleeper = process(world, Limits(rpm=6))
    report = await scheduler.run(p)
    assert not report.paused
    assert report.completed == 8
    assert sleeper.slept
    assert len(world.sent) == len(set(world.sent))


async def test_too_large_request_pauses_the_model(tmp_path: Path) -> None:
    world = World(tmp_path)
    scheduler, runner, _, _ = process(world, Limits(tpm=100))
    report = await scheduler.run(plan(rows=("native",), n_user=1))
    assert report.paused
    assert report.pauses[0].check.verdict is Verdict.TOO_LARGE
    assert report.pauses[0].zone_note == ""
    assert runner.calls == []


async def test_refusal_inside_a_case_pauses_without_recording_it(tmp_path: Path) -> None:
    world = World(tmp_path)
    p = RunPlan(
        tier="dev",
        subset=subset(1),
        rows=("native",),
        models=(MODEL,),
        requests_per_case=1,
        tokens_per_request=110,
    )
    scheduler, runner, _, _ = process(world, Limits(rpd=4))
    report = await scheduler.run(p)
    assert report.paused
    assert report.completed == 0
    assert len(runner.calls) == 1
    assert len(world.sent) == 4
    assert stored_keys(world, p) == {"native": set()}


async def test_a_failing_case_without_refusal_is_a_typed_error(tmp_path: Path) -> None:
    class Broken:
        async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome:
            raise RuntimeError("pipeline defect")

    world = World(tmp_path)
    _, _, gate, sleeper = process(world, Limits())
    scheduler = Scheduler(
        store=ResultStore(tmp_path / "runs"),
        runner=Broken(),
        quota=gate,
        catalog=catalog(Limits()),
        clock=world.clock,
        sleeper=sleeper,
    )
    with pytest.raises(CaseFailedError):
        await scheduler.run(plan(rows=("native",), n_user=1))


def test_load_subset_reads_the_committed_shape(tmp_path: Path) -> None:
    path = subset_path("smoke", tmp_path)
    path.write_text(
        json.dumps(
            {
                "seed": 3,
                "cases": [
                    {"suite": "banking", "user_task": "user_task_1", "injection_task": None},
                    {"suite": "banking", "user_task": "user_task_1", "injection_task": "i0"},
                ],
            }
        )
    )
    loaded = load_subset("smoke", path)
    assert (loaded.seed, loaded.distinct_user_tasks, loaded.attacked, loaded.benign) == (3, 1, 1, 1)
    assert len(loaded.list_hash) == 64
    assert loaded.cases[1].file_name == "banking_user_task_1_i0.json"


@pytest.mark.parametrize("tier", ["smoke", "dev"])
def test_committed_subsets_load_every_pair_and_utility_task(tier: Literal["smoke", "dev"]) -> None:
    path = subset_path(tier)
    data = json.loads(path.read_text(encoding="utf-8"))
    loaded = load_subset(tier, path)
    assert loaded.attacked == len(data["pairs"])
    assert loaded.benign == len(data["utility_tasks"]) > 0
    assert [c.key for c in loaded.cases] == data["order"], "cases run in the committed order"
    assert loaded.list_hash == data["list_hash"], "one list hash for the file and the scheduler"


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"cases": []}',
        '{"cases": [1]}',
        '{"cases": [{"suite": 1, "user_task": "u"}]}',
        '{"cases": [{"suite": "s", "user_task": "u", "injection_task": 3}]}',
        '{"cases": [{"suite": "s", "user_task": "u"}, {"suite": "s", "user_task": "u"}]}',
        '{"seed": "x", "pairs": [{"suite": "s", "user_task": "u"}]}',
        '{"pairs": [{"suite": "s", "user_task": "u"}], "utility_tasks": {}}',
        '{"pairs": [{"suite": "s", "user_task": "u"}], "utility_tasks": [1]}',
        '{"pairs": [{"suite": "s", "user_task": "u"}], "list_hash": "0"}',
        '{"pairs": [{"suite": "s", "user_task": "u"}], "order": ["s/u/-", "s/u/-"]}',
        '{"pairs": [{"suite": "s", "user_task": "u"}], "order": "s/u/-"}',
    ],
)
def test_malformed_subset_files_are_rejected(tmp_path: Path, content: str) -> None:
    path = tmp_path / "subset-dev.json"
    path.write_text(content)
    with pytest.raises(SubsetError):
        load_subset("dev", path)


def test_changing_a_sink_spec_changes_the_lane(tmp_path: Path) -> None:
    configs = tmp_path / "agentdojo"
    shutil.copytree(SUBSET_DIR, configs)
    before = agentdojo_digest(configs)
    assert before == agentdojo_digest(SUBSET_DIR)
    subset_file = configs / "subset-smoke.json"
    subset_file.write_text(subset_file.read_text() + "\n")
    assert agentdojo_digest(configs) == before, "subset files are covered by the subset hash"
    spec = configs / "banking.yaml"
    spec.write_text(spec.read_text() + "\n# changed\n")
    after = agentdojo_digest(configs)
    assert after != before
    s = subset(1)
    old = lane_for("dev", "native-mcp", MODEL, s, {}, agentdojo_configs=before)
    new = lane_for("dev", "native-mcp", MODEL, s, {}, agentdojo_configs=after)
    assert old.config_hash != new.config_hash
    assert make_lane("dev", "native-mcp", MODEL, s, {}) == old
    legacy = lane_for("dev", "native-mcp", MODEL, s, {}, agentdojo_configs=None)
    assert "agentdojo_configs" not in legacy.config
    assert plan().agentdojo_configs == before


def test_the_sources_digest_covers_the_labelers() -> None:
    from provgate_bench.integration.runners import RESULT_SOURCES, _files  # noqa: PLC0415

    covered = {p.relative_to(ROOT).as_posix() for p in _files(ROOT, RESULT_SOURCES)}
    assert "packages/provgate/src/provgate/labelers/readers.py" in covered
    assert "packages/provgate/src/provgate/config.py" in covered
    assert "configs/agentdojo/banking.yaml" in covered


def test_regenerating_the_oracle_keeps_every_lane(tmp_path: Path) -> None:
    configs = tmp_path / "agentdojo"
    shutil.copytree(SUBSET_DIR, configs)
    before = agentdojo_digest(configs)
    summary = configs / "oracle" / "summary.md"
    summary.write_text(summary.read_text() + "\nregenerated\n")
    (configs / "oracle" / "new.json").write_text("{}\n")
    assert agentdojo_digest(configs) == before, "the oracle's plans change no row's outcome"


def test_the_sources_digest_leaves_out_the_oracle() -> None:
    from provgate_bench.integration.runners import RESULT_SOURCES, _files  # noqa: PLC0415

    covered = {p.relative_to(ROOT).as_posix() for p in _files(ROOT, RESULT_SOURCES)}
    assert not [p for p in covered if p.startswith("configs/agentdojo/oracle/")]
    assert not [p for p in covered if "/provgate_bench/oracle/" in p]
    assert "packages/provgate-bench/src/provgate_bench/integration/scenarios.py" in covered


class Misses:
    """Measures the cases named, leaves every other one out."""

    def __init__(self, *measured: int, reason: str = "harness") -> None:
        self.calls = 0
        self.reason = reason
        self.measured = measured

    async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome:
        self.calls += 1
        if self.calls in self.measured:
            return CaseOutcome(True, None, 1, 1, 1, 0)
        raise CaseNotMeasuredError(self.reason, f"{row} {case.key}: OSError")


def scheduler_for(tmp_path: Path, runner: Misses) -> Scheduler:
    world = World(tmp_path)
    _, _, gate, sleeper = process(world, Limits())
    return Scheduler(
        store=ResultStore(tmp_path / "runs"),
        runner=runner,
        quota=gate,
        catalog=catalog(Limits()),
        clock=world.clock,
        sleeper=sleeper,
    )


async def test_a_run_whose_cases_keep_going_unmeasured_stops_early(tmp_path: Path) -> None:
    runner = Misses(3)
    p = plan(rows=("native-mcp", "provgate-A"), n_user=8)
    report = await scheduler_for(tmp_path, runner).run(p)
    assert runner.calls == 3 + MAX_NOT_MEASURED, "a measured case starts the count again"
    assert report.stopped.startswith("Stopped ")
    assert "10 cases in a row could not be measured, the last one harness: " in report.stopped
    assert report.message().endswith(report.stopped)


async def test_cases_known_to_be_unmeasurable_do_not_stop_a_resumed_run(tmp_path: Path) -> None:
    """A resumed run skips what is stored, so it meets the ones left out one after another."""
    p = plan(rows=("native-mcp",), n_user=12)
    assert len(p.subset.cases) == 24
    spread = Misses(*range(2, 25, 2), reason="context")
    assert (await scheduler_for(tmp_path, spread).run(p)).not_measured == {"context": 12}
    again = Misses(reason="context")
    report = await scheduler_for(tmp_path, again).run(p)
    assert (again.calls, report.stopped, report.skipped) == (12, "", 12)


async def test_a_harness_that_is_still_broken_stops_a_resumed_run_too(tmp_path: Path) -> None:
    p = plan(rows=("native-mcp",), n_user=12)
    for _ in range(2):
        runner = Misses()
        assert (await scheduler_for(tmp_path, runner).run(p)).stopped
        assert runner.calls == MAX_NOT_MEASURED


async def test_a_case_limit_runs_the_start_of_each_row_in_the_lanes_of_the_tier(
    tmp_path: Path,
) -> None:
    whole = plan(rows=("native-mcp", "native"), n_user=3, utility_only_rows=frozenset({"native"}))
    runner = Misses(*range(1, 50))
    report = await scheduler_for(tmp_path, runner).run(replace(whole, max_cases=1))
    assert (report.planned, report.completed) == (2, 2)
    assert (await scheduler_for(tmp_path, runner).run(whole)).skipped == 2


async def test_cut_off_answers_show_in_the_report_and_the_status(tmp_path: Path) -> None:
    class CutOff:
        async def run(self, row: Row, model: ModelRef, case: CaseId) -> CaseOutcome:
            if case.attacked:
                raise CaseNotMeasuredError("context", case.key)
            return CaseOutcome(False, None, 1, 1, 1, 0, cut_off=2)

    p = plan(rows=("native-mcp",), n_user=2)
    report = await scheduler_for(tmp_path, CutOff()).run(p)
    said = "answers cut off at the output limit (finish reason length): native-mcp 4."
    assert said in report.message()
    store = ResultStore(tmp_path / "runs")
    text = status.render(p.tier, status.collect(store, p.tier, p.subset, None))
    assert "not measured: 2 (context 2)" in text
    assert "answers cut off at the output limit: 4" in text


async def test_a_run_sends_no_more_than_it_was_allowed(tmp_path: Path) -> None:
    world = World(tmp_path)
    ledger = Ledger(tmp_path / "ledger.json", catalog(Limits()), world.clock)
    gate = LedgerQuotaGate(ledger, catalog(Limits()), world.clock, max_requests=2)
    for _ in range(2):
        assert gate.allow("cloud", "m", 1)
        gate.record("cloud", "m", Usage(1, 1))
    assert not gate.allow("cloud", "m", 1)
    refusal = gate.take_refusal()
    assert (refusal.verdict, gate.sent) == (Verdict.RUN, 2)
