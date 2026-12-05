"""The soak loop with a fake harness, a manual clock and a scripted memory probe."""

import json
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from itertools import islice
from pathlib import Path

import pytest
from provgate.clock import ManualClock
from provgate_bench.soak import (
    AuditCheck,
    MemorySample,
    ProcMemoryProbe,
    SoakCall,
    SoakConfig,
    main,
    plateaued,
    workload,
)


class FakeHarness:
    """Decides as the workload expects, or wrongly on every ``wrong_every``-th call;
    each call takes 10 ms."""

    def __init__(self, clock: ManualClock, audit_ok: bool, wrong_every: int = 0) -> None:
        self.clock = clock
        self.audit_ok = audit_ok
        self.wrong_every = wrong_every
        self.contexts: set[str] = set()
        self.calls = 0

    async def call(self, call: SoakCall) -> str:
        self.clock.advance(0.01)
        self.calls += 1
        self.contexts.add(call.context)
        wrong = self.wrong_every and self.calls % self.wrong_every == 0
        if wrong:
            return "allowed" if call.expect != "allowed" else "denied"
        return call.expect

    async def verify_audit(self) -> AuditCheck:
        return AuditCheck(self.audit_ok, self.calls, self.calls // 100 + 1)


class ScriptedProbe:
    def __init__(self, rss: list[int]) -> None:
        self.rss = rss
        self.taken = 0

    def sample(self, t: float) -> MemorySample:
        value = self.rss[min(self.taken, len(self.rss) - 1)]
        self.taken += 1
        return MemorySample(t, value, value + 100, value + 200, 10 + self.taken % 2)


def factory_for(
    clock: ManualClock, configs: list[SoakConfig], audit_ok: bool = True, wrong_every: int = 0
):
    harnesses: list[FakeHarness] = []

    @asynccontextmanager
    async def factory(config: SoakConfig) -> AsyncIterator[FakeHarness]:
        configs.append(config)
        harness = FakeHarness(clock, audit_ok, wrong_every)
        harnesses.append(harness)
        yield harness

    return factory, harnesses


def test_workload_is_seeded_and_mixed() -> None:
    config = SoakConfig(seed=4)
    first_run = list(islice(workload(config), 2000))
    assert first_run == list(islice(workload(config), 2000))
    assert first_run != list(islice(workload(SoakConfig(seed=5)), 2000))
    kinds = Counter(c.expect for c in first_run)
    assert kinds["allowed"] > kinds["denied"] > kinds["approval"] > 0
    assert len({c.context for c in first_run}) == 50


@pytest.mark.parametrize(
    ("rss", "expected"),
    [
        ([100] * 5, None),
        ([100, 100, 100, 100, 104, 104], True),
        ([100, 100, 100, 100, 110, 110], False),
        ([90, 95, 100, 100, 98, 97, 96, 95, 94], True),
    ],
)
def test_plateau_rule(rss: list[int], expected: bool | None) -> None:
    assert plateaued(rss) is expected


def test_soak_writes_its_result_and_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = ManualClock()
    configs: list[SoakConfig] = []
    factory, harnesses = factory_for(clock, configs)
    probe = ScriptedProbe([1000] * 20)
    out = tmp_path / "soak" / "result.json"
    argv = ["--seconds", "10", "--seed", "3", "--out", str(out)]
    assert main(argv, factory=factory, clock=clock, probe=probe) == 0
    result = json.loads(out.read_text())
    assert result["calls"] in {1000, 1001}  # 0.01 s steps accumulate in floating point
    assert harnesses[0].contexts == {f"ctx-{i:02d}" for i in range(50)}
    assert configs == [SoakConfig(seed=3)]
    assert result["unexpected_decisions"] == 0
    assert sum(result["decisions"].values()) == result["calls"]
    assert result["memory"]["plateaued"] is True
    assert result["memory"]["hwm_kb"] == 1100
    assert len(result["samples"]) >= 10
    assert result["audit"]["ok"] is True
    assert result["fds"]["max"] == 11
    assert "soak: 100" in capsys.readouterr().out


def test_soak_fails_when_a_decision_is_not_the_expected_one(tmp_path: Path) -> None:
    clock = ManualClock()
    factory, _ = factory_for(clock, [], wrong_every=50)
    out = tmp_path / "wrong.json"
    flat = ScriptedProbe([1000] * 20)
    assert (
        main(["--seconds", "10", "--out", str(out)], factory=factory, clock=clock, probe=flat) == 1
    )
    assert json.loads(out.read_text())["unexpected_decisions"] == 20


def test_soak_fails_on_growth_or_a_broken_chain(tmp_path: Path) -> None:
    clock = ManualClock()
    factory, _ = factory_for(clock, [])
    growing = ScriptedProbe(list(range(1000, 3000, 100)))
    argv = ["--seconds", "10", "--out", str(tmp_path / "a.json")]
    assert main(argv, factory=factory, clock=clock, probe=growing) == 1
    factory, _ = factory_for(clock, [], audit_ok=False)
    argv = ["--seconds", "10", "--out", str(tmp_path / "b.json")]
    assert main(argv, factory=factory, clock=clock, probe=ScriptedProbe([5] * 20)) == 1


def test_unwired_soak_runs_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--seconds", "1", "--out", str(tmp_path / "r.json")]) == 0
    assert "No soak harness given" in capsys.readouterr().out
    assert not (tmp_path / "r.json").exists()


def test_proc_probe_reads_this_process(tmp_path: Path) -> None:
    sample = ProcMemoryProbe().sample(0.0)
    assert sample.rss_kb > 0
    assert sample.hwm_kb >= sample.rss_kb
    assert sample.fds > 0
    missing = ProcMemoryProbe(tmp_path / "nothing").sample(1.0)
    assert (missing.rss_kb, missing.fds) == (0, 0)
    assert missing.maxrss_kb > 0
