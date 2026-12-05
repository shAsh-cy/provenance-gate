"""Collect perf runs and assemble ``perf.json``.

Responsibility: run the floor on every transport ``runs`` times; when a
gateway harness is wired, measure the gateway's added p50 and p99 over the
stdio and HTTP floors for 1, 16 and 64 KB results with its stage breakdown;
time the micro-benchmark hooks; then report every number as the median of
the runs with min and max, and every budget as met or missed with its
measured value. A budget whose number was not measured is reported with
``measured: null`` and ``met: null``. It must not invent, drop or favourably
round a number: a budget's measured value is rounded up, never down.
"""

from __future__ import annotations

import math
import os
import platform
import statistics
import sys
from collections import defaultdict
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field

from provgate.canonical import JsonObject, JsonValue

from provgate_bench.perf.floor import Load, Sample, floor_client, measure, time_calls
from provgate_bench.perf.harness import (
    STAGES,
    GatewayHarness,
    PerfHooks,
    Stage,
    ToolCaller,
    Transport,
)

FLOOR_TRANSPORTS: tuple[Transport, ...] = ("memory", "stdio", "http")
GATEWAY_TRANSPORTS: tuple[Transport, ...] = ("stdio", "http")
PAYLOADS = (1024, 16 * 1024, 64 * 1024)
LABEL_CALLS = 20
POLICY_CALLS = 2000
ADDED_P50_BUDGET_US = 500.0
ADDED_P99_BUDGET_US = 2000.0
LABEL_1MB_BUDGET_MS = 10.0
POLICY_HIT_BUDGET_US = 20.0

Point = tuple[Transport, int]


@dataclass(slots=True)
class Collected:
    """Per-run values; every list has one entry per run that measured it."""

    floor: dict[Transport, list[Sample]] = field(default_factory=lambda: defaultdict(list))
    added_p50: dict[Point, list[float]] = field(default_factory=lambda: defaultdict(list))
    added_p99: dict[Point, list[float]] = field(default_factory=lambda: defaultdict(list))
    stages: dict[Point, dict[Stage, list[float]]] = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(list))
    )
    label_ms: list[float] = field(default_factory=list)
    policy_us: list[float] = field(default_factory=list)
    mode_a_us: list[float] = field(default_factory=list)


FloorOpener = Callable[[Transport], AbstractAsyncContextManager[ToolCaller]]


async def collect(
    runs: int, load: Load, hooks: PerfHooks, opener: FloorOpener = floor_client
) -> Collected:
    collected = Collected()
    for _ in range(runs):
        await _run_once(load, hooks, collected, opener)
    return collected


async def _run_once(load: Load, hooks: PerfHooks, c: Collected, opener: FloorOpener) -> None:
    for transport in FLOOR_TRANSPORTS:
        async with opener(transport) as client:
            c.floor[transport].append(await measure(client, load))
            if hooks.harness is not None and transport in GATEWAY_TRANSPORTS:
                await _gateway(transport, client, load, hooks.harness, c)
    if hooks.label_1mb is not None:
        c.label_ms.append(statistics.median(time_calls(hooks.label_1mb, LABEL_CALLS)) / 1000)
    if hooks.policy_cache_hit is not None:
        c.policy_us.append(statistics.median(time_calls(hooks.policy_cache_hit, POLICY_CALLS)))
    if hooks.mode_a_overhead is not None:
        c.mode_a_us.append(statistics.median(await hooks.mode_a_overhead()))


async def _gateway(
    transport: Transport, floor: ToolCaller, load: Load, harness: GatewayHarness, c: Collected
) -> None:
    async with harness.connect(transport) as gateway:
        for size in PAYLOADS:
            base = await measure(floor, load, size)
            harness.take_stages()
            through = await measure(gateway, load, size, harness.check_result)
            stages = harness.take_stages()
            point = (transport, size)
            c.added_p50[point].append(through.p50_us - base.p50_us)
            c.added_p99[point].append(through.p99_us - base.p99_us)
            for stage in STAGES:
                if stages.get(stage):
                    c.stages[point][stage].append(statistics.median(stages[stage]))


# ---- assembly ---------------------------------------------------------------------


def spread(values: Sequence[float]) -> JsonObject:
    return {
        "median": round(statistics.median(values), 1),
        "min": round(min(values), 1),
        "max": round(max(values), 1),
    }


def floor_rows(c: Collected) -> list[JsonValue]:
    return [
        {
            "transport": t,
            "p50_us": spread([s.p50_us for s in c.floor[t]]),
            "p99_us": spread([s.p99_us for s in c.floor[t]]),
            "throughput_rps": spread([s.rps for s in c.floor[t]]),
        }
        for t in FLOOR_TRANSPORTS
        if c.floor.get(t)
    ]


def gateway_rows(c: Collected) -> list[JsonValue]:
    rows: list[JsonValue] = []
    for transport in GATEWAY_TRANSPORTS:
        for size in PAYLOADS:
            point = (transport, size)
            if not c.added_p50.get(point):
                continue
            stages: list[JsonValue] = [
                {"stage": s, "p50_us": spread(v)} for s, v in c.stages[point].items() if v
            ]
            rows.append(
                {
                    "transport": transport,
                    "payload_bytes": size,
                    "added_p50_us": spread(c.added_p50[point]),
                    "added_p99_us": spread(c.added_p99[point]),
                    "stages": stages,
                }
            )
    return rows


def micro(c: Collected) -> JsonObject:
    out: JsonObject = {}
    for key, values in (
        ("label_1mb_p50_ms", c.label_ms),
        ("policy_cache_hit_p50_us", c.policy_us),
        ("mode_a_plan_overhead_us", c.mode_a_us),
    ):
        if values:
            out[key] = spread(values)
    return out


def budget(name: str, target: float, measured: float | None, unit: str) -> JsonObject:
    """``measured`` is rounded up to 0.1 for display; ``met`` uses the unrounded value."""
    shown = None if measured is None else math.ceil(measured * 10) / 10
    met = None if measured is None else measured <= target
    return {
        "name": name,
        "target": target,
        "measured": shown,
        "unit": unit,
        "met": met,
        "adr": None,
    }


def _worst_median(values: dict[Point, list[float]], transport: Transport) -> float | None:
    medians = [
        statistics.median(values[(transport, s)]) for s in PAYLOADS if values.get((transport, s))
    ]
    return max(medians) if medians else None


def _median_or_none(values: Sequence[float]) -> float | None:
    return statistics.median(values) if values else None


def budgets(c: Collected) -> list[JsonValue]:
    rows: list[JsonValue] = []
    for t in GATEWAY_TRANSPORTS:
        rows.append(
            budget(
                f"added p50 over the {t} floor, results up to 64 KB (worst payload)",
                ADDED_P50_BUDGET_US,
                _worst_median(c.added_p50, t),
                "us",
            )
        )
        rows.append(
            budget(
                f"added p99 over the {t} floor, results up to 64 KB (worst payload)",
                ADDED_P99_BUDGET_US,
                _worst_median(c.added_p99, t),
                "us",
            )
        )
    rows.append(
        budget("label a 1 MB result, p50", LABEL_1MB_BUDGET_MS, _median_or_none(c.label_ms), "ms")
    )
    rows.append(
        budget(
            "policy decision on a cache hit, p50",
            POLICY_HIT_BUDGET_US,
            _median_or_none(c.policy_us),
            "us",
        )
    )
    return rows


def machine(load: Load) -> JsonObject:
    return {
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "cpus": os.cpu_count() or 0,
        "calls_per_run": load.calls,
        "warmup_calls": load.warmup,
    }


def build(c: Collected, runs: int, load: Load, generated_at: str) -> JsonObject:
    return {
        "schema": "provgate.perf/1",
        "generated_at": generated_at,
        "runs": runs,
        "machine": machine(load),
        "floor": floor_rows(c),
        "gateway": gateway_rows(c),
        "micro": micro(c),
        "budgets": budgets(c),
    }
