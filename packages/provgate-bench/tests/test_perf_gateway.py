"""The perf gateway: stage timing is exclusive, decides nothing, and checks every call."""

from __future__ import annotations

from pathlib import Path

import pytest
from mcp_relay.types import ToolCall, ToolResult
from provgate import wire
from provgate_bench.integration import perf_gateway as pg
from provgate_bench.perf.floor import Load, MeasureError, measure

CALL = ToolCall(server_id="s", tool="t", arguments={}, context_id="c", request_id="1", meta={})
OK = ToolResult(content=[{"type": "text", "text": "ok"}])


class FakeClock:
    """A clock that moves only when a test spends time on it."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def spend(self, seconds: float) -> None:
        self.now += seconds


class _Spends:
    """An interceptor that spends ``before`` seconds itself, of which ``leaf`` in an audit."""

    def __init__(self, clock: FakeClock, before: float, leaf: float = 0.0) -> None:
        self.clock = clock
        self.before = before
        self.leaf = leaf

    async def on_call(self, call: ToolCall, call_next: object) -> ToolResult:
        self.clock.spend(self.before)
        with pg.leaf_timer("audit"):
            self.clock.spend(self.leaf)
        return await call_next(call)  # type: ignore[operator]

    def on_list_tools(self, server_id: str, tools: object) -> list[object]:
        return []


async def test_stage_time_excludes_downstream_and_leaf_time() -> None:
    clock = FakeClock()
    sink = pg.StageSink()
    outer = pg.TimedStage(_Spends(clock, 0.01, leaf=0.02), "policy")  # type: ignore[arg-type]
    inner = pg.TimedStage(_Spends(clock, 0.03), "label")  # type: ignore[arg-type]
    frame = pg.FrameStage(sink, clock)

    async def upstream(call: ToolCall) -> ToolResult:
        clock.spend(0.04)
        return OK

    async def chain_inner(call: ToolCall) -> ToolResult:
        return await inner.on_call(call, upstream)

    async def chain_outer(call: ToolCall) -> ToolResult:
        return await outer.on_call(call, chain_inner)

    assert await frame.on_call(CALL, chain_outer) is OK
    (totals,) = sink.calls
    assert totals["policy"] == pytest.approx(10_000)
    assert totals["audit"] == pytest.approx(20_000)
    assert totals["label"] == pytest.approx(30_000)
    assert set(totals) == {"policy", "audit", "label"}, "upstream time is in no stage"


async def test_timing_outside_a_frame_records_nothing() -> None:
    clock = FakeClock()
    stage = pg.TimedStage(_Spends(clock, 0.5, leaf=0.5), "policy")  # type: ignore[arg-type]

    async def upstream(call: ToolCall) -> ToolResult:
        return OK

    assert await stage.on_call(CALL, upstream) is OK


def test_unknown_interceptors_are_left_untimed() -> None:
    stage = _Spends(FakeClock(), 0.0)
    assert pg.timed(stage) is stage  # type: ignore[arg-type]


class _Result:
    def __init__(self, is_error: bool, meta: dict[str, object]) -> None:
        self.is_error = is_error
        self.meta = meta


def test_a_gateway_call_must_succeed_with_a_decision_id(tmp_path: Path) -> None:
    harness = pg.GatewayPerfHarness(tmp_path)
    harness.check_result(_Result(False, {wire.DECISION_ID: "d1"}))
    with pytest.raises(MeasureError):
        harness.check_result(_Result(False, {}))
    with pytest.raises(MeasureError):
        harness.check_result(_Result(True, {wire.DECISION_ID: "d1"}))


class _Failing:
    async def call_tool(self, name: str, arguments: object = None) -> object:
        return _Result(True, {})


async def test_measure_fails_on_an_erroring_call() -> None:
    with pytest.raises(MeasureError):
        await measure(_Failing(), Load(calls=2, warmup=0))  # type: ignore[arg-type]


@pytest.mark.slow
async def test_memory_harness_times_every_measured_stage(tmp_path: Path) -> None:
    harness = pg.GatewayPerfHarness(tmp_path)
    async with harness.connect("memory") as client:
        await measure(client, Load(calls=5, warmup=1), check=harness.check_result)
    assert harness.take_stages() == {}, "the gateway that measures added latency is untimed"
    async with harness.connect_timed("memory") as client:
        await measure(client, Load(calls=20, warmup=2), check=harness.check_result)
    stages = harness.take_stages()
    assert set(stages) == {"policy", "label", "codec", "audit", "encode"}
    assert all(len(v) == 22 for v in stages.values())
    assert harness.take_stages() == {}


@pytest.mark.slow
def test_micro_benchmarks_run(tmp_path: Path) -> None:
    assert pg.policy_cache_hit(tmp_path / "p")().allowed  # type: ignore[attr-defined]
    labels = pg.label_1mb(tmp_path / "l")()
    assert labels is not None
