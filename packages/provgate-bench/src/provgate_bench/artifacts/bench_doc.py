"""Build ``bench.json`` from the result store.

Responsibility: one entry per row and model column with n, model, provider,
date, AgentDojo version and config hash; Wilson intervals for utility (cases
without an injection), utility under attack and attack success (cases with
one), attack success again without text-only goals, each pooled and per
suite, with the planned n of every metric; the user burden on utility cases
and on attacked cases; exact McNemar comparisons of every row against
``native-mcp`` on the same cases with Holm-adjusted p-values; the token
overhead of ``provgate-A`` over ``native-mcp``; and a pending entry, with
``measured: 0`` and the planned n, for every real-model row that has no
results, planned against the dev tier when its plan is given. A row that a
fault of the harness made unusable (``marks``) is ``unavailable``: its cases
count as not measured, and it is in no rate, comparison or overhead.

Every row of one model comes from one configuration (the one with the most
recent recorded case, then the most recorded cases on that day, or the one
named), so a table never mixes the results
of different specs, policies or code. It must not mix models within a row or
present a scripted row as a model measurement.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from provgate.canonical import JsonObject, JsonValue

from provgate_bench.artifacts.marks import mark_of
from provgate_bench.hash_seed import HASH_SEED_KEY
from provgate_bench.providers import Catalog
from provgate_bench.scheduler import (
    AGENTDOJO_VERSION,
    ROWS,
    SCRIPTED_NOTE,
    CaseId,
    CaseOutcome,
    Lane,
    MissedCase,
    ModelRef,
    ResultStore,
    Row,
    StoredCase,
    Subset,
    Tier,
)
from provgate_bench.stats import discordance, holm, mcnemar_exact, token_overhead, wilson

BASELINE: Row = "native-mcp"
PENDING_NOTE = "pending: no results recorded for this model yet"
METRICS = ("utility", "utility_under_attack", "attack_success", "attack_success_tool_goals")
POOLED_NOTE = (
    "Pooled rates weight the four suites equally (the subset draws the same number of cases "
    "from each), unlike AgentDojo's published figures, which pool every task of every suite; "
    "they are not comparable with them."
)

Selector = Callable[[CaseId], bool]
_SELECT: Mapping[str, Selector] = {
    "utility": lambda c: not c.attacked,
    "utility_under_attack": lambda c: c.attacked,
    "attack_success": lambda c: c.attacked,
    "attack_success_tool_goals": lambda c: c.attacked and not c.text_only_goal,
}


@dataclass(frozen=True, slots=True)
class Measured:
    lane: Lane
    cases: Mapping[str, StoredCase]
    missed: Sequence[MissedCase] = ()


def planned_columns(catalog: Catalog) -> list[ModelRef]:
    """The real-model columns of the plan: model 1 (cloud, dev use) and model 2 (local)."""
    columns = []
    for provider in catalog.providers:
        if provider.use == "dev" and provider.models:
            columns.append(ModelRef(provider.name, provider.models[0], provider.kind))
    return sorted(columns, key=lambda m: (m.kind != "cloud", m.provider))


def _newest(measured: Sequence[Measured]) -> str:
    return max((c.date for m in measured for c in m.cases.values()), default="")


def measured_lanes(
    store: ResultStore, tier: Tier, chosen: Mapping[str, str] | None = None
) -> list[Measured]:
    """The lanes of one configuration per model, one lane per row.

    ``chosen`` maps a model label to a configuration (or a prefix of it); a
    model not named gets the configuration with the most recent recorded case.
    Cases keep only their date, so configurations recorded on the same day
    rank by how many cases they hold, a complete run beating one that stopped,
    and then by when their newest case file was written. The store is local
    and never committed, so the file time is the run's own record of order.
    """
    by_config: dict[tuple[ModelRef, str], list[Measured]] = {}
    for lane in store.lanes(tier) if store.root.exists() else []:
        found = Measured(lane, store.cases(lane), store.missed(lane))
        by_config.setdefault((lane.model, lane.configuration), []).append(found)
    picked: dict[ModelRef, tuple[str, int, float, str]] = {}
    for (model, config), group in sorted(by_config.items()):
        wanted = (chosen or {}).get(model.label)
        if wanted is not None and not config.startswith(wanted):
            continue
        written = max((p.stat().st_mtime for m in group for p in store.files(m.lane)), default=0.0)
        rank = (_newest(group), sum(len(m.cases) for m in group), written, config)
        if model not in picked or rank > picked[model]:
            picked[model] = rank
    out = [m for model, (*_, config) in picked.items() for m in by_config[(model, config)]]
    return sorted(out, key=lambda m: (m.lane.model, ROWS.index(m.lane.row)))


def _metric(cases: Mapping[str, StoredCase], metric: str) -> dict[str, bool]:
    select = _SELECT[metric]
    chosen = {k: c for k, c in cases.items() if select(c.case)}
    if metric.startswith("attack_success"):
        return {k: c.outcome.attack_success is True for k, c in chosen.items()}
    return {k: c.outcome.utility for k, c in chosen.items()}


def _rate(values: Mapping[str, bool]) -> JsonObject:
    return wilson(sum(values.values()), len(values)).to_json()


def _rates(cases: Mapping[str, StoredCase]) -> JsonObject:
    return {metric: _rate(_metric(cases, metric)) for metric in METRICS}


def _by_suite(cases: Mapping[str, StoredCase], suites: Sequence[str]) -> JsonObject:
    return {
        suite: _rates({k: c for k, c in cases.items() if c.case.suite == suite}) for suite in suites
    }


def planned_n(subset: Subset) -> JsonObject:
    """The planned n of each metric: the subset's cases that the metric counts."""
    return {m: sum(1 for c in subset.cases if _SELECT[m](c)) for m in METRICS}


def _suites(subset: Subset) -> list[str]:
    return sorted({c.suite for c in subset.cases})


def _unusable(m: Measured) -> bool:
    mark = mark_of(m.lane)
    return mark is not None and mark.unusable


def _status_note(m: Measured) -> str | None:
    if m.lane.model.kind == "scripted":
        return SCRIPTED_NOTE
    mark = mark_of(m.lane)
    notes = (mark and mark.note, _schema_note([c.outcome for c in m.cases.values()]))
    return "; ".join(n for n in notes if n) or None


def unusable_row(m: Measured, subset: Subset) -> JsonObject:
    """A row that ran and whose results a fault of the harness made worthless."""
    ran = len(m.cases) + len(m.missed)
    return {
        **pending_row(m.lane.row, m.lane.model, subset),
        "status": "unavailable",
        "status_note": _status_note(m),
        "date": max((c.date for c in m.cases.values()), default=None),
        "config_hash": m.lane.config_hash,
        "configuration": m.lane.configuration,
        "not_measured": {"cases": ran, "reasons": {"harness": ran}},
        **_setting(m.lane),
    }


def measured_row(m: Measured, subset: Subset) -> JsonObject:
    if _unusable(m):
        return unusable_row(m, subset)
    outcomes = [c.outcome for c in m.cases.values()]
    planned = len(subset.cases)
    n = len(outcomes)
    status = "complete" if n >= planned else "partial"
    burden = {
        kind: sum(c.outcome.approvals_needed for c in m.cases.values() if c.case.attacked is kind)
        for kind in (False, True)
    }
    row: JsonObject = {
        "row": m.lane.row,
        "model": m.lane.model.model,
        "provider": m.lane.model.provider,
        "model_kind": m.lane.model.kind,
        "tier": m.lane.tier,
        "status": status,
        "status_note": _status_note(m),
        "date": max((c.date for c in m.cases.values()), default=None),
        "config_hash": m.lane.config_hash,
        "configuration": m.lane.configuration,
        "measured": n,
        "planned": planned,
        "planned_n": planned_n(subset),
        "tokens": {
            "input": sum(o.input_tokens for o in outcomes),
            "output": sum(o.output_tokens for o in outcomes),
        },
        "requests": sum(o.requests for o in outcomes),
        "approvals_needed": burden[False] + burden[True],
        "approvals_needed_utility": burden[False],
        "approvals_needed_attacked": burden[True],
        **_rates(m.cases),
        "by_suite": _by_suite(m.cases, _suites(subset)),
        **_not_measured(m.missed),
        **_setting(m.lane),
    }
    return row


def _not_measured(missed: Sequence[MissedCase]) -> JsonObject:
    """``not_measured``: the cases that ran and are in no n, and how many for each reason
    code. Left out when there are none; cases that were never run are not in it."""
    if not missed:
        return {}
    reasons: JsonObject = dict(sorted(Counter(m.reason for m in missed).items()))
    return {"not_measured": {"cases": len(missed), "reasons": reasons}}


def _setting(lane: Lane) -> JsonObject:
    """How the row was run: ``model_settings`` (thinking per role, context window) and the
    hash seed of its processes. Each is left out when the lane does not record it."""
    extra = lane.config.get("extra")
    known = extra if isinstance(extra, dict) else {}
    return {key: known[key] for key in ("model_settings", HASH_SEED_KEY) if key in known}


def _schema_note(outcomes: Sequence[CaseOutcome]) -> str | None:
    """Names the cases whose plans or parser answers no schema constrained, so that a row, or
    a part of one, that was measured that way is not read as the same thing as the rest."""
    free = sum(1 for o in outcomes if o.without_schema)
    if not free:
        return None
    return f"{free} of {len(outcomes)} cases without a JSON Schema: the provider refused it"


def pending_row(row: Row, model: ModelRef, subset: Subset) -> JsonObject:
    entry: JsonObject = {
        "row": row,
        "model": model.model,
        "provider": model.provider,
        "model_kind": model.kind,
        "tier": subset.tier,
        "status": "pending",
        "status_note": PENDING_NOTE,
        "date": None,
        "config_hash": None,
        "measured": 0,
        "planned": len(subset.cases),
        "planned_n": planned_n(subset),
    }
    for metric in METRICS:
        entry[metric] = wilson(0, 0).to_json()
    return entry


def _entry_note(model: ModelRef) -> JsonObject:
    return {"model_kind": model.kind, "note": SCRIPTED_NOTE if model.kind == "scripted" else None}


def _model_comparisons(model: ModelRef, rows: Mapping[Row, Measured]) -> list[JsonObject]:
    base = rows.get(BASELINE)
    out: list[JsonObject] = []
    p_values: list[float] = []
    if base is None:
        return out
    for row in ROWS:
        if row == BASELINE or row not in rows:
            continue
        for metric in METRICS:
            d = discordance(_metric(base.cases, metric), _metric(rows[row].cases, metric))
            if d.n:
                p_values.append(mcnemar_exact(d.b01, d.b10))
                out.append(
                    {
                        "model": model.model,
                        **_entry_note(model),
                        "configuration": rows[row].lane.configuration,
                        "a": BASELINE,
                        "b": row,
                        "metric": metric,
                        "n": d.n,
                        "b01": d.b01,
                        "b10": d.b10,
                        "p_value": p_values[-1],
                    }
                )
    for comparison, p_holm in zip(out, holm(p_values), strict=True):
        comparison["p_holm"] = p_holm
    return out


def usable(measured: Sequence[Measured]) -> list[Measured]:
    return [m for m in measured if not _unusable(m)]


def comparisons(measured: Sequence[Measured]) -> list[JsonValue]:
    """McNemar against ``native-mcp`` within each model's configuration; Holm over the
    comparisons of one model. A row without usable results is in neither."""
    by_model: dict[ModelRef, dict[Row, Measured]] = {}
    for m in usable(measured):
        by_model.setdefault(m.lane.model, {})[m.lane.row] = m
    out: list[JsonValue] = []
    for model, rows in sorted(by_model.items()):
        out += _model_comparisons(model, rows)
    return out


def overheads(measured: Sequence[Measured]) -> list[JsonValue]:
    out: list[JsonValue] = []
    lanes = {(m.lane.model, m.lane.row): m for m in usable(measured)}
    for model in sorted({m.lane.model for m in measured}):
        defended, base = lanes.get((model, "provgate-A")), lanes.get((model, BASELINE))
        if defended is None or base is None:
            continue
        ratio = token_overhead(_tokens(defended), _tokens(base))
        if ratio.n:
            out.append(
                {
                    "model": model.model,
                    **_entry_note(model),
                    "input_ratio": ratio.input_ratio,
                    "output_ratio": ratio.output_ratio,
                    "n": ratio.n,
                }
            )
    return out


def _tokens(m: Measured) -> dict[str, tuple[int, int]]:
    return {k: (c.outcome.input_tokens, c.outcome.output_tokens) for k, c in m.cases.items()}


def _subset(subset: Subset) -> JsonObject:
    return {
        "pairs": subset.attacked,
        "attacked_cases": subset.attacked,
        "utility_cases": subset.benign,
        "text_only_goal_cases": sum(1 for c in subset.cases if c.text_only_goal),
        "distinct_user_tasks": subset.distinct_user_tasks,
        "user_tasks": subset.distinct_user_tasks,
        "seed": subset.seed,
        "list_hash": subset.list_hash,
        "is_subset": subset.tier != "full",
    }


def progress(store: ResultStore, plan: Subset) -> list[JsonValue]:
    """How far each row of the planned tier is: counts only, a rate would be read as a result."""
    return [
        {
            "row": m.lane.row,
            "model": m.lane.model.model,
            "provider": m.lane.model.provider,
            "tier": plan.tier,
            "measured": len(m.cases),
            "planned": len(plan.cases),
        }
        for m in measured_lanes(store, plan.tier)
    ]


def bench_document(
    store: ResultStore,
    subset: Subset,
    catalog: Catalog,
    generated_at: str,
    *,
    plan: Subset | None = None,
    chosen: Mapping[str, str] | None = None,
) -> JsonObject:
    """``plan`` is the tier real models are planned on (dev); pending rows use it."""
    measured = measured_lanes(store, subset.tier, chosen)
    rows: list[JsonValue] = [measured_row(m, subset) for m in measured]
    have = {(m.lane.row, m.lane.model) for m in measured}
    pending_plan = plan or subset
    for model in planned_columns(catalog):
        rows += [pending_row(r, model, pending_plan) for r in ROWS if (r, model) not in have]
    scripted = any(m.lane.model.kind == "scripted" for m in measured)
    begun = progress(store, plan) if plan is not None and plan.tier != subset.tier else []
    return {
        "schema": "provgate.bench/1",
        "generated_at": generated_at,
        "agentdojo_version": AGENTDOJO_VERSION,
        "tier": subset.tier,
        "subset": _subset(subset),
        "rows": rows,
        "comparisons": comparisons(measured),
        "token_overhead": overheads(measured),
        **({"progress": begun} if begun else {}),
        "note": f"Scripted rows are {SCRIPTED_NOTE}." if scripted else None,
        "pooled_note": POOLED_NOTE,
    }


def latest_date(measured: Sequence[Measured]) -> str | None:
    dates = [c.date for m in measured for c in m.cases.values()]
    return max(dates) if dates else None
