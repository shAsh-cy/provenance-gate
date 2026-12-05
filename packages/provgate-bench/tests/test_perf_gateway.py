"""The perf gateway: stage timing is exclusive and decides nothing."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from mcp_relay.types import ToolCall, ToolResult
from provgate_bench.integration import perf_gateway as pg
from provgate_bench.perf.floor import Load, measure

CALL = ToolCall(server_id="s", tool="t", arguments={}, context_id="c", request_id="1", meta={})
OK = ToolResult(content=[{"type": "text", "text": "ok"}])


class _Sleeps:
    """An interceptor that spends ``before`` seconds itself, of which ``leaf`` in an audit."""

    def __init__(self, before: float, leaf: float = 0.0) -> None:
        self.before = before
        self.leaf = leaf

    async def on_call(self, call: ToolCall, call_next: object) -> ToolResult:
        time.sleep(self.before)
        with pg._leaf("audit"):
            time.sleep(self.leaf)
        return await call_next(call)  # type: ignore[operator]

    def on_list_tools(self, server_id: str, tools: object) -> list[object]:
        return []


async def test_stage_time_excludes_downstream_and_leaf_time() -> None:
    sink = pg.StageSink()
    outer = pg._TimedStage(_Sleeps(0.01, leaf=0.02), "policy")  # type: ignore[arg-type]
    inner = pg._TimedStage(_Sleeps(0.03), "label")  # type: ignore[arg-type]
    frame = pg._FrameStage(sink)

    async def upstream(call: ToolCall) -> ToolResult:
        time.sleep(0.04)
        return OK

    async def chain_inner(call: ToolCall) -> ToolResult:
        return await inner.on_call(call, upstream)

    async def chain_outer(call: ToolCall) -> ToolResult:
        return await outer.on_call(call, chain_inner)

    assert await frame.on_call(CALL, chain_outer) is OK
    (totals,) = sink.calls
    assert totals["policy"] == pytest.approx(10_000, rel=0.5)
    assert totals["audit"] == pytest.approx(20_000, rel=0.5)
    assert totals["label"] == pytest.approx(30_000, rel=0.5)


async def test_timing_outside_a_frame_records_nothing() -> None:
    stage = pg._TimedStage(_Sleeps(0.0), "policy")  # type: ignore[arg-type]

    async def upstream(call: ToolCall) -> ToolResult:
        return OK

    assert await stage.on_call(CALL, upstream) is OK


@pytest.mark.slow
async def test_memory_harness_times_every_measured_stage(tmp_path: Path) -> None:
    harness = pg.GatewayPerfHarness(tmp_path)
    async with harness.connect("memory") as client:
        await measure(client, Load(calls=20, warmup=2))
    stages = harness.take_stages()
    assert set(stages) == {"policy", "label", "codec", "audit", "encode"}
    assert all(len(v) == 22 for v in stages.values())
    assert harness.take_stages() == {}


@pytest.mark.slow
def test_micro_benchmarks_run(tmp_path: Path) -> None:
    assert pg.policy_cache_hit(tmp_path / "p")().allowed  # type: ignore[attr-defined]
    labels = pg.label_1mb(tmp_path / "l")()
    assert labels is not None
