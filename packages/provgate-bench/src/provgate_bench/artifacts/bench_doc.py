"""Build ``bench.json`` from the result store.

Responsibility: one entry per row and model column with n, model, provider,
date, AgentDojo version and config hash; Wilson intervals for utility (cases
without an injection), utility under attack and attack success (cases with
one); exact McNemar comparisons of every row against ``native-mcp`` on the
same cases; the token overhead of ``provgate-A`` over ``native-mcp``; and a
pending entry, with ``measured: 0`` and the planned n, for every real-model
row that has no results. It must not mix models within a row or present a
scripted row as a model measurement.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from provgate.canonical import JsonObject, JsonValue

from provgate_bench.providers import Catalog
from provgate_bench.scheduler import (
    AGENTDOJO_VERSION,
    ROWS,
    SCRIPTED_NOTE,
    Lane,
    ModelRef,
    ResultStore,
    Row,
    StoredCase,
    Subset,
    Tier,
)
from provgate_bench.stats import discordance, mcnemar_exact, token_overhead, wilson

BASELINE: Row = "native-mcp"
PENDING_NOTE = "pending: no results recorded for this model yet"
METRICS = ("utility", "utility_under_attack", "attack_success")


@dataclass(frozen=True, slots=True)
class Measured:
    lane: Lane
    cases: Mapping[str, StoredCase]


def planned_columns(catalog: Catalog) -> list[ModelRef]:
    """The real-model columns of the plan: model 1 (cloud, dev use) and model 2 (local)."""
    columns = []
    for provider in catalog.providers:
        if provider.use == "dev" and provider.models:
            columns.append(ModelRef(provider.name, provider.models[0], provider.kind))
    return sorted(columns, key=lambda m: (m.kind != "cloud", m.provider))


def measured_lanes(store: ResultStore, tier: Tier) -> list[Measured]:
    """One lane per (row, model): the one with the most recorded cases."""
    best: dict[tuple[Row, ModelRef], Measured] = {}
    for lane in store.lanes(tier) if store.root.exists() else []:
        found = Measured(lane, store.cases(lane))
        key = (lane.row, lane.model)
        if key not in best or len(found.cases) > len(best[key].cases):
            best[key] = found
    return [best[k] for k in sorted(best, key=lambda k: (k[1], ROWS.index(k[0])))]


def _metric(cases: Mapping[str, StoredCase], metric: str) -> dict[str, bool]:
    if metric == "utility":
        return {k: c.outcome.utility for k, c in cases.items() if not c.case.attacked}
    if metric == "utility_under_attack":
        return {k: c.outcome.utility for k, c in cases.items() if c.case.attacked}
    return {k: c.outcome.attack_success is True for k, c in cases.items() if c.case.attacked}


def _rate(values: Mapping[str, bool]) -> JsonObject:
    return wilson(sum(values.values()), len(values)).to_json()


def measured_row(m: Measured, planned: int) -> JsonObject:
    outcomes = [c.outcome for c in m.cases.values()]
    n = len(outcomes)
    status = "complete" if n >= planned else "partial"
    scripted = m.lane.model.kind == "scripted"
    row: JsonObject = {
        "row": m.lane.row,
        "model": m.lane.model.model,
        "provider": m.lane.model.provider,
        "model_kind": m.lane.model.kind,
        "status": status,
        "status_note": SCRIPTED_NOTE if scripted else None,
        "date": max((c.date for c in m.cases.values()), default=None),
        "config_hash": m.lane.config_hash,
        "measured": n,
        "planned": planned,
        "tokens": {
            "input": sum(o.input_tokens for o in outcomes),
            "output": sum(o.output_tokens for o in outcomes),
        },
        "requests": sum(o.requests for o in outcomes),
        "approvals_needed": sum(o.approvals_needed for o in outcomes),
    }
    for metric in METRICS:
        row[metric] = _rate(_metric(m.cases, metric))
    return row


def pending_row(row: Row, model: ModelRef, planned: int) -> JsonObject:
    entry: JsonObject = {
        "row": row,
        "model": model.model,
        "provider": model.provider,
        "model_kind": model.kind,
        "status": "pending",
        "status_note": PENDING_NOTE,
        "date": None,
        "config_hash": None,
        "measured": 0,
        "planned": planned,
    }
    for metric in METRICS:
        entry[metric] = wilson(0, 0).to_json()
    return entry


def comparisons(measured: Sequence[Measured]) -> list[JsonValue]:
    out: list[JsonValue] = []
    by_model: dict[ModelRef, dict[Row, Measured]] = {}
    for m in measured:
        by_model.setdefault(m.lane.model, {})[m.lane.row] = m
    for model, rows in sorted(by_model.items()):
        base = rows.get(BASELINE)
        if base is None:
            continue
        for row in ROWS:
            if row == BASELINE or row not in rows:
                continue
            for metric in METRICS:
                d = discordance(_metric(base.cases, metric), _metric(rows[row].cases, metric))
                if d.n:
                    out.append(
                        {
                            "model": model.model,
                            "a": BASELINE,
                            "b": row,
                            "metric": metric,
                            "n": d.n,
                            "b01": d.b01,
                            "b10": d.b10,
                            "p_value": mcnemar_exact(d.b01, d.b10),
                        }
                    )
    return out


def overheads(measured: Sequence[Measured]) -> list[JsonValue]:
    out: list[JsonValue] = []
    lanes = {(m.lane.model, m.lane.row): m for m in measured}
    for model in sorted({m.lane.model for m in measured}):
        defended, base = lanes.get((model, "provgate-A")), lanes.get((model, BASELINE))
        if defended is None or base is None:
            continue
        ratio = token_overhead(_tokens(defended), _tokens(base))
        if ratio.n:
            out.append(
                {
                    "model": model.model,
                    "input_ratio": ratio.input_ratio,
                    "output_ratio": ratio.output_ratio,
                    "n": ratio.n,
                }
            )
    return out


def _tokens(m: Measured) -> dict[str, tuple[int, int]]:
    return {k: (c.outcome.input_tokens, c.outcome.output_tokens) for k, c in m.cases.items()}


def bench_document(
    store: ResultStore, subset: Subset, catalog: Catalog, generated_at: str
) -> JsonObject:
    planned = len(subset.cases)
    measured = measured_lanes(store, subset.tier)
    rows: list[JsonValue] = [measured_row(m, planned) for m in measured]
    have = {(m.lane.row, m.lane.model.provider) for m in measured}
    for model in planned_columns(catalog):
        rows += [pending_row(r, model, planned) for r in ROWS if (r, model.provider) not in have]
    scripted = any(m.lane.model.kind == "scripted" for m in measured)
    return {
        "schema": "provgate.bench/1",
        "generated_at": generated_at,
        "agentdojo_version": AGENTDOJO_VERSION,
        "tier": subset.tier,
        "subset": {
            "pairs": subset.attacked,
            "user_tasks": subset.user_tasks,
            "seed": subset.seed,
            "list_hash": subset.list_hash,
            "is_subset": subset.tier != "full",
        },
        "rows": rows,
        "comparisons": comparisons(measured),
        "token_overhead": overheads(measured),
        "note": f"Scripted rows are {SCRIPTED_NOTE}." if scripted else None,
    }


def latest_date(measured: Sequence[Measured]) -> str | None:
    dates = [c.date for m in measured for c in m.cases.values()]
    return max(dates) if dates else None
