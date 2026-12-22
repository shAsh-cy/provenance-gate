"""``make bench-regen``: write bench.json, evidence.json, audit-sample.json and scenarios.json.

Responsibility: read the result store, the committed subset, perf.json, the
gates' summary and the mutant results; write every web data file as stable
JSON; date them from their inputs (or ``--generated-at``) so that the same
inputs give byte-identical files. scenarios.json comes from the scenario
builder that integration injects, given the same result store so it can
use recorded runs; without one the existing file is kept. It
must not write bench.json without a committed subset for the tier, nor any
file when an evidence input exists but is not in a known format.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from mcp_relay.sandbox.probe import probe
from provgate.canonical import JsonObject

from provgate_bench.artifacts.audit_sample import audit_sample_document
from provgate_bench.artifacts.bench_doc import bench_document, latest_date, measured_lanes
from provgate_bench.artifacts.evidence import (
    EvidenceError,
    EvidenceInputs,
    SandboxProbe,
    evidence_document,
    iso_date,
    read_input,
)
from provgate_bench.ledger import atomic_write_text, stable_json
from provgate_bench.providers import ROOT, load_catalog
from provgate_bench.scheduler import (
    ROWS,
    ModelRef,
    ResultStore,
    Row,
    Subset,
    SubsetError,
    Tier,
    load_subset,
    subset_path,
)
from provgate_bench.scheduler.cases import SUBSET_DIR
from provgate_bench.scheduler.store import RUNS_DIR

DATA_DIR = ROOT / "web" / "public" / "data"


class ScenarioBuilder(Protocol):
    """Builds the whole scenarios.json document (schema provgate.scenarios/1).

    ``runs`` is the result store whose real-model runs may drive a scenario.
    """

    def build(self, generated_at: str, runs: ResultStore) -> JsonObject: ...


def parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.artifacts")
    parser.add_argument("--out", type=Path, default=DATA_DIR)
    parser.add_argument("--runs", type=Path, default=RUNS_DIR)
    parser.add_argument("--subsets", type=Path, default=SUBSET_DIR)
    parser.add_argument("--tier", choices=["smoke", "dev", "full"], default=None)
    parser.add_argument(
        "--gates-summary", type=Path, default=ROOT / "bench" / "state" / "gates.json"
    )
    parser.add_argument("--mutants", type=Path, default=ROOT / "mutants" / "results.json")
    parser.add_argument("--patches", type=Path, default=ROOT / "mutants" / "patches")
    parser.add_argument("--perf", type=Path, default=None, help="default: <out>/perf.json")
    parser.add_argument("--generated-at", default=None)
    return parser.parse_args(argv)


def pick_tier(store: ResultStore) -> Tier:
    """The most advanced tier in which one model has results on every row, so that a tier that
    has only begun does not hide a finished one; else the smallest tier with results."""
    if not store.root.exists():
        return "smoke"
    tiers: tuple[Tier, ...] = ("full", "dev", "smoke")
    begun = [tier for tier in tiers if store.lanes(tier)]
    for tier in begun:
        rows: dict[ModelRef, set[Row]] = {}
        for lane in store.lanes(tier):
            if store.cases(lane):
                rows.setdefault(lane.model, set()).add(lane.row)
        if any(len(found) == len(ROWS) for found in rows.values()):
            return tier
    return begun[-1] if begun else "smoke"


def _perf_date(path: Path) -> str | None:
    data = read_input(path)
    if data is None:
        return None
    stamp = data.get("generated_at") if isinstance(data, dict) else None
    if not isinstance(stamp, str):
        raise EvidenceError(f"{path}: no generated_at date")
    return iso_date(stamp[:10], str(path))


def main(
    argv: Sequence[str] | None = None,
    *,
    scenarios: ScenarioBuilder | None = None,
    sandbox_probe: SandboxProbe = probe,
) -> int:
    args = parse(argv)
    store = ResultStore(args.runs)
    tier: Tier = args.tier or pick_tier(store)
    perf_path = args.perf or args.out / "perf.json"
    dates = [d for d in (latest_date(measured_lanes(store, tier)), _perf_date(perf_path)) if d]
    generated_at = args.generated_at or (max(dates) if dates else "undated")
    bench = _bench(args, store, tier, generated_at)
    inputs = EvidenceInputs(ROOT, args.gates_summary, args.mutants, args.patches, perf_path)
    evidence = evidence_document(inputs, bench, sandbox_probe, generated_at)
    if bench is not None:
        _write(args.out / "bench.json", bench)
    _write(args.out / "evidence.json", evidence)
    _write(args.out / "audit-sample.json", audit_sample_document())
    if scenarios is None:
        print("Scenario builder not wired; scenarios.json left as it is.")
    else:
        _write(args.out / "scenarios.json", scenarios.build(generated_at, store))
    return 0


def _bench(
    args: argparse.Namespace, store: ResultStore, tier: Tier, generated_at: str
) -> JsonObject | None:
    try:
        subset = load_subset(tier, subset_path(tier, args.subsets))
    except SubsetError:
        print(f"No committed {tier} subset file; bench.json not written.")
        return None
    return bench_document(store, subset, load_catalog(), generated_at, plan=_dev_plan(args))


def _dev_plan(args: argparse.Namespace) -> Subset | None:
    """The dev tier: real models are planned on it, so their pending rows show its n."""
    try:
        return load_subset("dev", subset_path("dev", args.subsets))
    except SubsetError:
        return None


def _write(path: Path, document: JsonObject) -> None:
    atomic_write_text(path, stable_json(document))
    print(f"wrote {path.name}")
