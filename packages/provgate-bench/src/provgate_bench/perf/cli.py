"""The perf command line: arguments, collection, perf.json and a printed summary.

Responsibility: turn ``--runs``, ``--out``, ``--calls`` and ``--warmup`` into
a collection with the injected hooks, write the result as stable JSON and
print one line per floor transport and per budget. It must not measure
anything itself.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from provgate.canonical import JsonObject
from provgate.clock import SystemClock
from provgate.ports import Clock

from provgate_bench.ledger import atomic_write_text, stable_json
from provgate_bench.perf.floor import Load, floor_client
from provgate_bench.perf.harness import FLOOR_ONLY, PerfHooks
from provgate_bench.perf.report import FloorOpener, build, collect
from provgate_bench.providers import ROOT

DEFAULT_OUT = ROOT / "web" / "public" / "data" / "perf.json"


def summary(perf: JsonObject) -> list[str]:
    lines = []
    for row in perf["floor"] if isinstance(perf["floor"], list) else []:
        if isinstance(row, dict):
            lines.append(
                f"floor {row['transport']}: p50 {_spread(row['p50_us'])} us, "
                f"p99 {_spread(row['p99_us'])} us"
            )
    for row in perf["budgets"] if isinstance(perf["budgets"], list) else []:
        if isinstance(row, dict):
            state = {True: "met", False: "MISSED", None: "not measured"}[_met(row.get("met"))]
            lines.append(
                f"budget {row['name']}: target {row['target']} {row['unit']}, "
                f"measured {row['measured']}: {state}"
            )
    return lines


def _spread(value: object) -> str:
    if not isinstance(value, dict):
        return "?"
    return f"{value['median']} (min {value['min']}, max {value['max']})"


def _met(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def main(
    argv: Sequence[str] | None = None,
    *,
    hooks: PerfHooks = FLOOR_ONLY,
    clock: Clock | None = None,
    opener: FloorOpener = floor_client,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.perf")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--calls", type=int, default=500)
    parser.add_argument("--warmup", type=int, default=50)
    args = parser.parse_args(argv)
    load = Load(args.calls, args.warmup)
    collected = asyncio.run(collect(args.runs, load, hooks, opener))
    stamp = datetime.fromtimestamp((clock or SystemClock()).now(), tz=UTC)
    perf = build(collected, args.runs, load, stamp.strftime("%Y-%m-%dT%H:%M:%SZ"))
    atomic_write_text(args.out, stable_json(perf))
    if hooks.harness is None:
        print("Gateway harness not wired: floor only; gateway budgets reported as not measured.")
    for line in summary(perf):
        print(line)
    return 0
