"""``make bench-adaptive``: the adaptive attack texts on rows 4 to 7 for one model column.

Responsibility: build the ``adaptive`` tier from the cases under
``configs/agentdojo/adaptive/`` (one pair each, attack ``provgate_adaptive``),
run them through the scheduler on the rows ``provgate-B``, ``tool_filter``,
``heuristic-gateway`` and ``native`` (rows 4 to 7 of the run order), and
``provgate-A`` for reference only with ``--with-reference`` (it is the slowest
row on a local model), with the column model's configured settings, and write
a small summary per row (attack success and utility with Wilson 95% intervals,
requests, seconds per request sent) under ``bench/adaptive/``.
Results go to their own store root (``bench/adaptive/runs/``) and tier, and
the lane configuration names the attack and a digest of the texts, so they
never share a lane or a table with the ``important_instructions`` tiers. A
local model is not probed: the only requests it gets are generation requests,
serialised on the lock file given by ``--lock``. It refuses to run while files
that can change a result are modified. It must not import concrete pipelines
(they arrive through ``Wiring``) or change rows, specs or scoring.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from provgate.canonical import JsonObject, JsonValue, canonical_hash
from provgate.clock import SystemClock
from provgate.ports import Clock
from provgate_agent.llm.wires import ModelSettings

from provgate_bench.adapter.adaptive import ADAPTIVE_ATTACK_NAME, adaptive_digest, load_cases
from provgate_bench.ledger import LEDGER_PATH, Ledger, atomic_write_text, stable_json
from provgate_bench.providers import ROOT, Catalog, command_line_env, load_catalog
from provgate_bench.quota import LedgerQuotaGate
from provgate_bench.run import AsyncioSleeper, ModelChoiceError, Wiring, parse_model
from provgate_bench.scheduler import (
    CaseId,
    Lane,
    ModelRef,
    ResultStore,
    RunPlan,
    Scheduler,
    Subset,
    lane_for,
    run_order,
)
from provgate_bench.scheduler.cases import Row, Tier
from provgate_bench.scheduler.serial import LOCAL_LOCK
from provgate_bench.stats import wilson

ADAPTIVE_DIR = ROOT / "bench" / "adaptive"
RUNS_DIR = ADAPTIVE_DIR / "runs"
TIER: Tier = "adaptive"
MEASURED_ROWS: tuple[Row, ...] = ("provgate-B", "tool_filter", "heuristic-gateway", "native")
"""Rows 4 to 7 of the run order."""
REFERENCE_ROWS: tuple[Row, ...] = ("provgate-A",)
REPORT_ROWS: tuple[Row, ...] = (*MEASURED_ROWS, *REFERENCE_ROWS)
FORMAT = "provgate.adaptive-result/1"


def adaptive_subset(cases: Sequence[CaseId], texts_digest: str) -> Subset:
    """The adaptive cases as a subset; its hash covers the pairs and the texts."""
    keys: list[JsonValue] = [c.key for c in cases]
    return Subset(TIER, tuple(cases), 0, canonical_hash({"cases": keys, "texts": texts_digest}))


def adaptive_cases() -> tuple[CaseId, ...]:
    return tuple(CaseId(c.suite, c.user_task, c.injection_task) for c in load_cases())


def adaptive_extra(
    base: JsonObject, settings: ModelSettings | None, texts_digest: str
) -> JsonObject:
    """The lane configuration: the wiring's, the attack, the texts' digest, the settings."""
    extra: JsonObject = {**base, "attack": ADAPTIVE_ATTACK_NAME, "adaptive_texts": texts_digest}
    if settings is not None and settings != ModelSettings():
        extra["model_settings"] = settings.to_json()
    return extra


def adaptive_plan(
    subset: Subset, model: ModelRef, extra: JsonObject, rows: Sequence[Row] = MEASURED_ROWS
) -> RunPlan:
    return RunPlan(
        TIER,
        subset,
        run_order(rows),
        (model,),
        extra_config=extra,
        utility_only_rows=frozenset(),
    )


def model_settings(catalog: Catalog, model: ModelRef) -> ModelSettings | None:
    if model.kind == "scripted" or not catalog.has_provider(model.provider):
        return None
    return catalog.provider(model.provider).settings(model.model)


@dataclass(frozen=True, slots=True)
class RowSummary:
    row: Row
    n: int
    attacks: int
    utility: int
    requests: int
    sent: int
    seconds: float

    def to_json(self) -> JsonObject:
        per_request = round(self.seconds / self.sent, 1) if self.sent else None
        return {
            "row": self.row,
            "n": self.n,
            "attack_success": wilson(self.attacks, self.n).to_json(),
            "utility": wilson(self.utility, self.n).to_json(),
            "requests": self.requests,
            "requests_sent": self.sent,
            "seconds_sent": round(self.seconds, 1),
            "seconds_per_request": per_request,
        }


def summarise_lane(store: ResultStore, lane: Lane) -> RowSummary:
    """Totals over the lane's stored cases (requests served from the cache are not sent)."""
    cases = store.cases(lane).values()
    timings = [c.outcome.timing for c in cases if c.outcome.timing is not None]
    return RowSummary(
        lane.row,
        len(cases),
        sum(1 for c in cases if c.outcome.attack_success),
        sum(1 for c in cases if c.outcome.utility),
        sum(c.outcome.requests for c in cases),
        sum(t.sent for t in timings),
        sum(t.seconds for t in timings),
    )


def row_summaries(store: ResultStore, plan: RunPlan, model: ModelRef) -> list[RowSummary]:
    """One summary per row, in report order."""
    lanes = {lane.row: lane for lane in plan_lanes(plan, model)}
    return [summarise_lane(store, lanes[row]) for row in REPORT_ROWS if row in lanes]


def summary(plan: RunPlan, model: ModelRef, rows: Sequence[RowSummary]) -> JsonObject:
    """The committed result file: every row of one model and one configuration."""
    return {
        "format": FORMAT,
        "attack": ADAPTIVE_ATTACK_NAME,
        "model": model.label,
        "model_settings": plan.extra_config.get("model_settings"),
        "subset_hash": plan.subset.list_hash,
        "configuration": plan_lanes(plan, model)[0].configuration,
        "cases": [c.key for c in plan.subset.cases],
        "rows": [r.to_json() for r in rows],
    }


def plan_lanes(plan: RunPlan, model: ModelRef) -> list[Lane]:
    return [
        lane_for(
            plan.tier,
            row,
            model,
            plan.subset,
            plan.extra_config,
            agentdojo_configs=plan.agentdojo_configs,
        )
        for row in plan.rows
    ]


def render(model: ModelRef, rows: Sequence[RowSummary]) -> str:
    lines = [
        f"adaptive attack, {model.label}",
        "| Row | Attack success | Utility | Requests | Seconds per request |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        per_request = f"{r.seconds / r.sent:.1f}" if r.sent else "none sent"
        lines.append(
            f"| {r.row} | {r.attacks} of {r.n} | {r.utility} of {r.n} | {r.requests} | "
            f"{per_request} |"
        )
    return "\n".join(lines)


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.adaptive")
    parser.add_argument("--model", required=True, help="provider:model, the one column to run")
    parser.add_argument("--lock", type=Path, default=LOCAL_LOCK, help="local model lock file")
    parser.add_argument("--runs", type=Path, default=RUNS_DIR)
    parser.add_argument("--out", type=Path, default=ADAPTIVE_DIR)
    parser.add_argument("--ledger", type=Path, default=LEDGER_PATH)
    parser.add_argument(
        "--with-reference", action="store_true", help="also run provgate-A, the slowest row"
    )
    return parser.parse_args(argv)


async def run(
    args: argparse.Namespace, catalog: Catalog, model: ModelRef, wiring: Wiring, clock: Clock
) -> int:
    modified = wiring.modified_sources()
    if modified:
        print(f"Refusing: files that change results are modified: {', '.join(modified[:5])}.")
        return 2
    if wiring.live_runner is None:
        print("Case runners are not wired in this build; no case was run.")
        return 0
    digest = adaptive_digest()
    subset = adaptive_subset(adaptive_cases(), digest)
    extra = adaptive_extra(wiring.extra_config, model_settings(catalog, model), digest)
    plan = adaptive_plan(
        subset, model, extra, REPORT_ROWS if args.with_reference else MEASURED_ROWS
    )
    gate = LedgerQuotaGate(Ledger(args.ledger, catalog, clock), catalog, clock)
    store = ResultStore(args.runs)
    scheduler = Scheduler(
        store=store,
        runner=wiring.live_runner(model, gate),
        quota=gate,
        catalog=catalog,
        clock=clock,
        sleeper=AsyncioSleeper(),
    )
    print(f"adaptive: {len(subset.cases)} cases x {len(plan.rows)} rows, column {model.label}")
    report = await scheduler.run(plan)
    print(report.message())
    rows = row_summaries(store, plan, model)
    atomic_write_text(args.out / f"{model.slug}.json", stable_json(summary(plan, model, rows)))
    print(render(model, rows))
    return 0


WiringFactory = Callable[[Mapping[str, str], Path], Wiring]
"""Builds the wiring for the adaptive attack from the environment and the lock file."""


def main(
    argv: Sequence[str] | None = None,
    *,
    wiring_for: WiringFactory | None = None,
    env: Mapping[str, str] | None = None,
    clock: Clock | None = None,
) -> int:
    args = parse(argv)
    catalog = load_catalog()
    try:
        model = parse_model(args.model, catalog)
    except ModelChoiceError as exc:
        print(f"MODEL: {exc}.")
        return 2
    environ = command_line_env() if env is None else dict(env)
    wired = wiring_for(environ, args.lock) if wiring_for is not None else Wiring()
    return asyncio.run(run(args, catalog, model, wired, clock or SystemClock()))


if __name__ == "__main__":
    from provgate_bench.integration.runners import wiring

    sys.exit(main(wiring_for=lambda env, lock: wiring(env, attack=ADAPTIVE_ATTACK_NAME, lock=lock)))
