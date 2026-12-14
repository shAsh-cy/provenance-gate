"""``make bench-project``: requests, tokens, days and price each tier would need.

Responsibility: from the smoke results in the store (requests per case from
any smoke run; tokens only from model runs, because scripted runs carry no
real token counts), or from a clearly labelled estimate when nothing was
measured, project per row the requests and tokens of the dev and full tiers,
the days each needs at a model's free daily request limit, the wall time of a
local model from its measured seconds per request (timed cases in the store,
else its latest model-check report), and the price on the configured paid
providers. ``native`` is projected on the utility cases only, as it runs on
the dev and full tiers. It spends nothing and sends nothing.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from provgate_bench.providers import ROOT, Catalog, Limits, Price, Provider, load_catalog
from provgate_bench.scheduler import (
    ROWS,
    UTILITY_ONLY,
    ModelRef,
    ResultStore,
    Row,
    StoredCase,
    SubsetError,
    Tier,
    load_subset,
    subset_path,
)
from provgate_bench.scheduler.cases import SUBSET_DIR
from provgate_bench.scheduler.store import RUNS_DIR

DEV_CASES_PLANNED = 100
"""Dev tier size when the subset file is not committed yet: 100 cases per row."""
DEV_UTILITY_PLANNED = 40
FULL_UTILITY = 97
FULL_CASES = 97 + 949
"""AgentDojo v1.2.2: 97 user tasks run without attack plus 949 (user, injection) pairs."""
MODEL_CHECK_DIR = ROOT / "bench" / "model-check"
EST_REQUESTS_PER_CASE = 5
EST_INPUT_PER_REQUEST = 4000
EST_OUTPUT_PER_REQUEST = 200
ESTIMATE_NOTE = (
    f"estimate, not measured: {EST_REQUESTS_PER_CASE} requests a case, "
    f"{EST_INPUT_PER_REQUEST} input and {EST_OUTPUT_PER_REQUEST} output tokens a request"
)


@dataclass(frozen=True, slots=True)
class PerCase:
    requests: float
    input_tokens: float
    output_tokens: float
    source: str


ESTIMATE = PerCase(
    EST_REQUESTS_PER_CASE,
    EST_REQUESTS_PER_CASE * EST_INPUT_PER_REQUEST,
    EST_REQUESTS_PER_CASE * EST_OUTPUT_PER_REQUEST,
    ESTIMATE_NOTE,
)


def per_case(cases: Sequence[StoredCase], model_measured: Sequence[StoredCase]) -> PerCase:
    """Requests from ``cases``; tokens per request from ``model_measured`` or the estimate."""
    if not cases:
        return ESTIMATE
    requests = sum(c.outcome.requests for c in cases) / len(cases)
    model_requests = sum(c.outcome.requests for c in model_measured)
    if model_requests:
        in_per = sum(c.outcome.input_tokens for c in model_measured) / model_requests
        out_per = sum(c.outcome.output_tokens for c in model_measured) / model_requests
        token_source = f"tokens measured on {len(model_measured)} model cases"
    else:
        in_per, out_per = EST_INPUT_PER_REQUEST, EST_OUTPUT_PER_REQUEST
        token_source = (
            f"tokens estimated ({EST_INPUT_PER_REQUEST} in, {EST_OUTPUT_PER_REQUEST} out a request)"
        )
    source = f"requests measured on {len(cases)} smoke cases; {token_source}"
    return PerCase(requests, requests * in_per, requests * out_per, source)


def measured_per_row(store: ResultStore) -> dict[Row, PerCase]:
    out: dict[Row, PerCase] = {}
    for row in ROWS:
        cases: list[StoredCase] = []
        model_cases: list[StoredCase] = []
        for lane in store.lanes("smoke"):
            if lane.row != row:
                continue
            stored = list(store.cases(lane).values())
            cases += stored
            if lane.model.kind != "scripted":
                model_cases += stored
        out[row] = per_case(cases, model_cases)
    return out


@dataclass(frozen=True, slots=True)
class Projection:
    row: Row
    cases: int
    requests: int
    input_tokens: int
    output_tokens: int
    source: str


@dataclass(frozen=True, slots=True)
class TierSize:
    cases: int
    utility: int
    note: str

    def for_row(self, row: Row) -> int:
        return self.utility if row in UTILITY_ONLY else self.cases


def project(size: TierSize | int, rows: Mapping[Row, PerCase]) -> list[Projection]:
    """Totals rounded up: a projection never understates what a run needs."""
    tier = size if isinstance(size, TierSize) else TierSize(size, size, "")
    out = []
    for row, pc in rows.items():
        cases = tier.for_row(row)
        out.append(
            Projection(
                row,
                cases,
                math.ceil(pc.requests * cases),
                math.ceil(pc.input_tokens * cases),
                math.ceil(pc.output_tokens * cases),
                pc.source,
            )
        )
    return out


def days_needed(requests: int, tokens: int, limits: Limits) -> int | None:
    """Quota days at the enforced daily request and token limits; None when neither exists."""
    bounds = [
        math.ceil(amount / limit)
        for amount, limit in ((requests, limits.rpd), (tokens, limits.tpd))
        if limit is not None and limit > 0
    ]
    return max(bounds) if bounds else None


def price(projections: Iterable[Projection], entry: Price) -> float:
    total_in = sum(p.input_tokens for p in projections)
    total_out = sum(p.output_tokens for p in projections)
    return total_in / 1e6 * entry.input_per_mtok + total_out / 1e6 * entry.output_per_mtok


# ---- local wall time ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Speed:
    seconds_per_request: float
    source: str


def stored_speed(store: ResultStore, model: ModelRef) -> Speed | None:
    """Seconds per sent request over every timed case of the model, any tier."""
    if not store.root.exists():
        return None
    sent, seconds = 0, 0.0
    for lane in store.lanes():
        if (lane.model.provider, lane.model.model) != (model.provider, model.model):
            continue
        for stored in store.cases(lane).values():
            timing = stored.outcome.timing
            if timing is not None:
                sent, seconds = sent + timing.sent, seconds + timing.seconds
    if not sent:
        return None
    return Speed(seconds / sent, f"measured on {sent} sent requests of benchmark cases")


def model_check_speed(reports: Path, model: ModelRef, think: str) -> Speed | None:
    """Seconds per sent request from the latest model-check report with that thinking setting."""
    for path in sorted((reports / model.slug).glob("*.json"), reverse=True):
        try:
            sent = json.loads(path.read_text(encoding="utf-8"))["variants"][think]["sent"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        value, count = sent.get("seconds_per_request"), sent.get("requests")
        if isinstance(value, int | float) and value > 0:
            return Speed(float(value), f"model-check {path.name}, think {think}, {count} requests")
    return None


def configured_think(provider: Provider, model: str) -> str:
    """The model-check variant matching the planner's configured thinking setting."""
    return "off" if provider.settings(model).think.get("planner") is False else "on"


@dataclass(frozen=True, slots=True)
class SpeedSources:
    store: ResultStore
    reports: Path

    def speed(self, provider: Provider, model: str) -> Speed | None:
        ref = ModelRef(provider.name, model, provider.kind)
        return stored_speed(self.store, ref) or model_check_speed(
            self.reports, ref, configured_think(provider, model)
        )


def wall_time(requests: int, speed: Speed | None) -> str:
    if speed is None:
        return "wall time not measured (make model-check MODEL=provider:model measures it)"
    hours = math.ceil(requests * speed.seconds_per_request / 360) / 10
    return (
        f"about {hours} hours of inference at {speed.seconds_per_request:.2f} s a request "
        f"({speed.source}; one request at a time, cached requests counted as sent)"
    )


# ---- rendering ----------------------------------------------------------------------


def tier_cases(tier: Tier, subset_dir: Path) -> TierSize:
    if tier == "full":
        return TierSize(FULL_CASES, FULL_UTILITY, "AgentDojo v1.2.2: 97 user tasks + 949 pairs")
    try:
        subset = load_subset(tier, subset_path(tier, subset_dir))
    except SubsetError:
        if tier == "dev":
            note = "planned size; subset file not committed yet"
            return TierSize(DEV_CASES_PLANNED, DEV_UTILITY_PLANNED, note)
        return TierSize(0, 0, "subset file not committed yet")
    return TierSize(len(subset.cases), subset.benign, f"committed subset {subset.list_hash[:12]}")


def render_tier(
    tier: Tier,
    size: TierSize,
    rows: Mapping[Row, PerCase],
    catalog: Catalog,
    speeds: SpeedSources | None = None,
) -> str:
    projections = project(size, rows)
    total = sum(p.requests for p in projections)
    lines = [
        f"{tier} tier: {size.cases} cases per row ({size.note}), {len(projections)} rows; "
        f"native on the {size.utility} utility cases only"
    ]
    for p in projections:
        lines.append(
            f"  {p.row:<18} cases {p.cases:>5}  requests {p.requests:>8}  "
            f"input tokens {p.input_tokens:>11}  "
            f"output tokens {p.output_tokens:>10}  [{p.source}]"
        )
    tokens = sum(p.input_tokens + p.output_tokens for p in projections)
    lines.append(f"  all rows: {total} requests and {tokens} tokens per model")
    lines += _days_lines(total, tokens, catalog, speeds)
    lines += [
        f"  price on {e.provider} {e.model}: {price(projections, e):.2f} USD per model "
        f"({e.input_per_mtok} in / {e.output_per_mtok} out per 1M tokens, {e.retrieved})"
        for e in catalog.prices
    ]
    return "\n".join(lines)


def _days_lines(
    total: int, tokens: int, catalog: Catalog, speeds: SpeedSources | None
) -> list[str]:
    lines = []
    for provider in catalog.providers:
        if provider.use == "none":
            continue
        for model in provider.models:
            limits = catalog.enforced_limits(provider.name, model)
            days = days_needed(total, tokens, limits)
            when = "no daily limit" if days is None else f"{days} quota days"
            if provider.kind == "local":
                speed = speeds.speed(provider, model) if speeds else None
                when += "; " + wall_time(total, speed)
            lines.append(f"  at the free limit of {provider.name}/{model}: {when}")
    return lines


def render(
    tiers: Sequence[Tier],
    store: ResultStore,
    catalog: Catalog,
    subset_dir: Path,
    reports: Path = MODEL_CHECK_DIR,
) -> str:
    rows = measured_per_row(store)
    speeds = SpeedSources(store, reports)
    blocks = ["Projection only: nothing is sent and nothing is spent."]
    for tier in tiers:
        blocks.append(render_tier(tier, tier_cases(tier, subset_dir), rows, catalog, speeds))
    return "\n\n".join(blocks)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m provgate_bench.project")
    parser.add_argument("--runs", type=Path, default=RUNS_DIR)
    parser.add_argument("--subsets", type=Path, default=SUBSET_DIR)
    parser.add_argument("--model-check", type=Path, default=MODEL_CHECK_DIR)
    parser.add_argument("--tier", choices=["dev", "full"], action="append")
    args = parser.parse_args(argv)
    tiers: list[Tier] = args.tier or ["dev", "full"]
    print(render(tiers, ResultStore(args.runs), load_catalog(), args.subsets, args.model_check))
    return 0


if __name__ == "__main__":
    sys.exit(main())
