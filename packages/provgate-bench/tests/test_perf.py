"""perf.json assembly with a fake gateway harness, and the real floor end to end.

The fake harness answers through the in-memory no-op server and reports
invented stage timings; its numbers exist only in these tests and are never
written to the committed perf.json.
"""

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from mcp import Client
from provgate.clock import ManualClock
from provgate_bench.perf.cli import main
from provgate_bench.perf.floor import Load, floor_client, measure, percentile, time_calls
from provgate_bench.perf.harness import FLOOR_ONLY, PerfHooks, Stage, ToolCaller, Transport
from provgate_bench.perf.report import budget, build, collect
from provgate_bench.perf.servers import noop_server, payload, proxy_server

ROOT = Path(__file__).resolve().parents[3]
SCHEMA = json.loads((ROOT / "schemas" / "perf.schema.json").read_text())
TINY = Load(calls=5, warmup=1)


@asynccontextmanager
async def memory_opener(transport: Transport) -> AsyncIterator[ToolCaller]:
    async with Client(noop_server()) as client:
        yield client


class SlowCaller:
    """Adds a fixed cost per call by calling the server twice."""

    def __init__(self, inner: ToolCaller) -> None:
        self.inner = inner

    async def call_tool(self, name: str, arguments: dict | None = None) -> object:
        await self.inner.call_tool(name, arguments)
        return await self.inner.call_tool(name, arguments)


class FakeHarness:
    def __init__(self) -> None:
        self.connected: list[Transport] = []
        self.checked = 0

    @asynccontextmanager
    async def _connect(self, transport: Transport) -> AsyncIterator[ToolCaller]:
        self.connected.append(transport)
        async with Client(noop_server()) as client:
            yield SlowCaller(client)

    def connect(self, transport: Transport):
        return self._connect(transport)

    def take_stages(self) -> Mapping[Stage, Sequence[float]]:
        return {"decode": [1.0, 3.0], "policy": [2.0], "audit": []}

    def check_result(self, result: object) -> None:
        self.checked += 1


async def overhead() -> Sequence[float]:
    return [10.0, 30.0, 20.0]


def validate(perf: dict) -> None:
    errors = list(Draft202012Validator(SCHEMA).iter_errors(perf))
    assert not errors, errors[:3]


async def test_floor_only_reports_unmeasured_budgets_as_null() -> None:
    collected = await collect(2, TINY, FLOOR_ONLY, memory_opener)
    perf = build(collected, 2, TINY, "2026-12-04T00:00:00Z")
    validate(perf)
    assert [row["transport"] for row in perf["floor"]] == ["memory", "stdio", "http"]
    assert perf["gateway"] == []
    assert perf["micro"] == {}
    assert all(b["measured"] is None and b["met"] is None for b in perf["budgets"])
    floor = perf["floor"][0]["p50_us"]
    assert floor["min"] <= floor["median"] <= floor["max"]


async def test_wired_hooks_fill_gateway_stages_micro_and_budgets() -> None:
    harness = FakeHarness()
    hooks = PerfHooks(
        harness=harness,
        label_1mb=lambda: payload(1024 * 1024),
        policy_cache_hit=lambda: None,
        mode_a_overhead=overhead,
    )
    collected = await collect(2, TINY, hooks, memory_opener)
    perf = build(collected, 2, TINY, "2026-12-04T00:00:00Z")
    validate(perf)
    assert harness.connected == ["stdio", "http", "stdio", "http"]
    assert harness.checked == 2 * 2 * 3 * (TINY.calls + TINY.warmup), "every gateway call checked"
    points = [(g["transport"], g["payload_bytes"]) for g in perf["gateway"]]
    assert points == [(t, s) for t in ("stdio", "http") for s in (1024, 16384, 65536)]
    stages = {s["stage"]: s["p50_us"]["median"] for s in perf["gateway"][0]["stages"]}
    assert stages == {"decode": 2.0, "policy": 2.0}
    assert perf["micro"]["mode_a_plan_overhead_us"]["median"] == 20.0
    assert set(perf["micro"]) == {
        "label_1mb_p50_ms",
        "policy_cache_hit_p50_us",
        "mode_a_plan_overhead_us",
    }
    assert all(b["measured"] is not None for b in perf["budgets"])
    policy = next(b for b in perf["budgets"] if b["name"].startswith("policy"))
    assert policy["met"] is True


def test_budget_rounds_up_and_judges_the_unrounded_value() -> None:
    missed = budget("x", 500.0, 500.04, "us")
    assert (missed["measured"], missed["met"]) == (500.1, False)
    met = budget("x", 500.0, 499.99, "us")
    assert (met["measured"], met["met"]) == (500.0, True)
    assert budget("x", 1.0, None, "ms")["met"] is None


def test_percentile_uses_the_nearest_rank_rule() -> None:
    values = list(range(100))
    assert percentile(values, 0.5) == 50
    assert percentile(values, 0.99) == 99
    assert percentile([7.0], 0.99) == 7.0
    with pytest.raises(ValueError, match="no samples"):
        percentile([], 0.5)
    assert len(time_calls(lambda: None, 3)) == 3


async def test_proxy_server_passes_results_through() -> None:
    async with Client(noop_server()) as upstream, Client(proxy_server(upstream)) as client:
        tools = await client.list_tools()
        assert [t.name for t in tools.tools] == ["noop"]
        result = await client.call_tool("noop", {"size": 16})
        assert result.content[0].text == "x" * 16
        sample = await measure(client, TINY, size=8)
        assert sample.p50_us <= sample.p99_us


def test_cli_writes_perf_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "perf.json"
    argv = ["--runs", "1", "--calls", "3", "--warmup", "0", "--out", str(out)]
    assert main(argv, clock=ManualClock(1_800_000_000.0), opener=memory_opener) == 0
    perf = json.loads(out.read_text())
    validate(perf)
    assert perf["generated_at"] == "2027-01-15T08:00:00Z"
    printed = capsys.readouterr().out
    assert "Gateway harness not wired" in printed
    assert "floor memory: p50" in printed
    assert "not measured" in printed


@pytest.mark.e2e
async def test_real_floor_on_every_transport() -> None:
    for transport in ("memory", "stdio", "http"):
        async with floor_client(transport) as client:
            sample = await measure(client, TINY)
            assert 0 < sample.p50_us <= sample.p99_us
