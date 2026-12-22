"""The perf command line: arguments, collection, perf.json and a printed summary.

Responsibility: turn ``--runs``, ``--out``, ``--calls`` and ``--warmup`` into
a collection with the injected hooks, take the quiet guard's verdict before,
during and after it, and write the result as stable JSON with the verdict; print one line
per floor transport and per budget. A result the guard refuses is marked
``"valid": false`` with the reasons, written to ``--rejected-out`` instead of
``--out`` (the published file is left as it was), and the exit status is
``EXIT_NOT_QUIET``. ``--check`` makes one short pass that shows only whether every
number can be measured: it takes no verdict and writes no file. It must not measure anything itself.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

from provgate.canonical import JsonObject
from provgate.clock import SystemClock
from provgate.ports import Clock

from provgate_bench.ledger import atomic_write_text, stable_json
from provgate_bench.perf.floor import Load, floor_client
from provgate_bench.perf.harness import FLOOR_ONLY, PerfHooks
from provgate_bench.perf.quiet import Verdict, combine
from provgate_bench.perf.report import FloorOpener, build, collect
from provgate_bench.providers import ROOT

DEFAULT_OUT = ROOT / "web" / "public" / "data" / "perf.json"
DEFAULT_REJECTED = ROOT / "bench" / "runs" / "perf-rejected.json"
EXIT_NOT_QUIET = 3
CHECK_LOAD = Load(calls=20, warmup=5)

type Guard = Callable[[], Verdict]
type Watch = Callable[[], Guard]
"""Starts a window that the returned function ends with a verdict."""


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


def _check(perf: JsonObject) -> int:
    budgets = perf["budgets"] if isinstance(perf["budgets"], list) else []
    rows = [row for row in budgets if isinstance(row, dict)]
    unmeasured = [str(row["name"]) for row in rows if row["measured"] is None]
    for name in unmeasured:
        print(f"not measured: {name}")
    print(
        f"{len(rows) - len(unmeasured)} of {len(rows)} budgets could be measured. After so few"
        " calls the numbers mean nothing, so none is shown or written."
    )
    return 1 if unmeasured else 0


def main(
    argv: Sequence[str] | None = None,
    *,
    guard: Guard,
    watch: Watch,
    hooks: PerfHooks = FLOOR_ONLY,
    clock: Clock | None = None,
    opener: FloorOpener = floor_client,
    reference: FloorOpener | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.perf")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--rejected-out", type=Path, default=DEFAULT_REJECTED)
    parser.add_argument("--calls", type=int, default=500)
    parser.add_argument("--warmup", type=int, default=50)
    parser.add_argument("--check", action="store_true", help="only see that it works")
    args = parser.parse_args(argv)
    if args.check:
        collected = asyncio.run(collect(1, CHECK_LOAD, hooks, opener, reference))
        return _check(build(collected, 1, CHECK_LOAD, ""))
    load = Load(args.calls, args.warmup)
    before = guard()
    end_of_run = watch()
    collected = asyncio.run(collect(args.runs, load, hooks, opener, reference))
    during = end_of_run()
    after = guard()
    stamp = datetime.fromtimestamp((clock or SystemClock()).now(), tz=UTC)
    perf = build(collected, args.runs, load, stamp.strftime("%Y-%m-%dT%H:%M:%SZ"))
    verdict = combine(before, during, after)
    perf["guard"] = verdict
    perf["valid"] = verdict["valid"]
    out = args.out if perf["valid"] else args.rejected_out
    atomic_write_text(out, stable_json(perf))
    if hooks.harness is None:
        print("Gateway harness not wired: floor only; gateway budgets reported as not measured.")
    for line in summary(perf):
        print(line)
    print(
        f"CPUs {before.cpu_idle_percent}% idle over {before.sample_seconds:g} s before and"
        f" {after.cpu_idle_percent}% over {after.sample_seconds:g} s after; others used"
        f" {during.others_cpu_percent}% of all CPUs in the {during.sample_seconds:g} s between;"
        f" written to {out}"
    )
    if perf["valid"]:
        return 0
    print(f"NOT PUBLISHED: the machine was not quiet; {args.out} was left unchanged.")
    for reason in verdict["reasons"] if isinstance(verdict["reasons"], list) else []:
        print(f"  {reason}")
    return EXIT_NOT_QUIET
