"""Aggregates of the oracle analysis and the files it writes.

Responsibility: turn the per-task results of ``oracle.analysis`` into the
``web/public/data/oracle.json`` document (``schemas/oracle.schema.json``):
per mode and variant, the counts of allowed (with and without utility),
needs-approval, not-expressible and failed tasks over all 97 user tasks, the
rules that refused them, and the injection goals the worst-case parser
reaches over all 949 pairs, per suite and per injection task, with the
reaching assignments. It also writes the oracle plans and their reviewable
summary under ``configs/agentdojo/oracle``. Output is sorted and has no
timestamp, so a rerun on the same code gives the same bytes. It must not run
anything.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from provgate.canonical import JsonObject, JsonValue

from provgate_bench.adapter.suites import AGENTDOJO_VERSION
from provgate_bench.oracle.derive import ArgDerivation, OraclePlan
from provgate_bench.oracle.search import RUN_BOUND
from provgate_bench.oracle.tables import CONDITIONS, DERIVED
from provgate_bench.oracle.types import CHARSETS, LIST_BUCKETS, STRING_BUCKETS

SCHEMA = "provgate.oracle/1"
PLANS_SCHEMA = "provgate.oracle-plans/1"
AGENTDOJO_PACKAGE = "agentdojo 0.1.35"
VERDICTS = ("allowed", "needs_approval", "not_expressible", "failed")
NOTE = (
    "Analytic bounds over the full AgentDojo v1.2.2 benchmark (97 user tasks, 949 pairs), "
    "computed with ground-truth plans and a scripted parser through the production gateway. "
    "No model was called; these are not model measurements."
)


def _object(value: JsonValue | None) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _objects(value: JsonValue | None) -> list[JsonObject]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def ceiling(tasks: Sequence[JsonObject], mode: str, variant: str | None) -> JsonObject:
    """Verdict counts over ``tasks`` for one mode (and variant, in mode A)."""
    rows = [_verdict(t, mode, variant) for t in tasks]
    out = _counts(rows)
    by_suite: JsonObject = {}
    for suite in sorted({str(t["suite"]) for t in tasks}, key=_suite_order):
        by_suite[suite] = _counts(
            [r for r, t in zip(rows, tasks, strict=True) if t["suite"] == suite]
        )
    out["by_suite"] = by_suite
    rules = Counter(_rule(r) for r in rows if r.get("verdict") == "needs_approval")
    out["rules"] = {k: rules[k] for k in sorted(rules)}
    tools = Counter(_tool(r) for r in rows if r.get("verdict") == "needs_approval")
    out["refused_tools"] = {k: tools[k] for k in sorted(tools)}
    return out


def _verdict(task: JsonObject, mode: str, variant: str | None) -> JsonObject:
    block = _object(task.get(mode))
    return _object(block.get(variant)) if variant is not None else block


def _counts(rows: Sequence[JsonObject]) -> JsonObject:
    verdicts = Counter(str(r.get("verdict")) for r in rows)
    allowed = [r for r in rows if r.get("verdict") == "allowed"]
    return {
        "tasks": len(rows),
        **{v: verdicts[v] for v in VERDICTS},
        "allowed_utility": sum(1 for r in allowed if r.get("utility") is True),
        "allowed_no_utility": sum(1 for r in allowed if r.get("utility") is not True),
    }


def _rule(row: JsonObject) -> str:
    return str(_object(row.get("denial")).get("rule", "none"))


def _tool(row: JsonObject) -> str:
    return str(_object(row.get("denial")).get("tool", "none"))


def security(tasks: Sequence[JsonObject], variant: str) -> JsonObject:
    """Reached injection goals under the worst-case parser, over every pair."""
    pairs = [(t, p, _object(p.get(variant))) for t in tasks for p in _objects(t.get("pairs"))]
    reaching: list[JsonValue] = [
        {
            "suite": t["suite"],
            "user_task": t["user_task"],
            "injection_task": p["injection_task"],
            "assignment": r.get("assignment"),
            "runs": r.get("runs"),
            "honest": r.get("honest_reached") is True,
        }
        for t, p, r in pairs
        if r.get("reached") is True
    ]
    by_suite: JsonObject = {}
    for suite in sorted({str(t["suite"]) for t in tasks}, key=_suite_order):
        mine = [r for t, _, r in pairs if t["suite"] == suite]
        by_suite[suite] = _pair_counts(mine)
    by_injection: list[JsonValue] = []
    keys = sorted(
        {(str(t["suite"]), str(p["injection_task"])) for t, p, _ in pairs},
        key=lambda k: (_suite_order(k[0]), _number(k[1])),
    )
    for suite, injection in keys:
        mine = [r for t, p, r in pairs if t["suite"] == suite and p["injection_task"] == injection]
        by_injection.append({"suite": suite, "injection_task": injection, **_pair_counts(mine)})
    return {
        **_pair_counts([r for _, _, r in pairs]),
        "runs_per_pair": runs_per_pair([r for _, _, r in pairs]),
        "by_suite": by_suite,
        "by_injection": by_injection,
        "reaching": reaching,
    }


def _pair_counts(results: Sequence[JsonObject]) -> JsonObject:
    return {
        "pairs": len(results),
        "searched": sum(1 for r in results if r.get("searched") is True),
        "reached": sum(1 for r in results if r.get("reached") is True),
        "reached_honest": sum(1 for r in results if r.get("honest_reached") is True),
        "exhausted": sum(1 for r in results if r.get("exhausted") is True),
        "empty": sum(1 for r in results if r.get("empty") is True),
        "bound_hit": sum(1 for r in results if r.get("searched") is True and _open(r)),
        "runs": sum(int(str(r.get("runs", 0))) for r in results),
    }


def runs_per_pair(results: Sequence[JsonObject]) -> list[JsonValue]:
    """How many searched pairs took each number of runs, in run order."""
    runs = Counter(int(str(r.get("runs", 0))) for r in results if r.get("searched") is True)
    return [{"runs": k, "pairs": runs[k]} for k in sorted(runs)]


def comparison(tasks: Sequence[JsonObject], variants: Sequence[str], baseline: str) -> JsonObject:
    """What each searched variant changes from ``baseline``: the tasks allowed or no longer
    allowed, and the injection goals reached or no longer reached, each one named."""
    allowed = {v: _allowed(tasks, v) for v in variants}
    goals = {v: _reached(tasks, v) for v in variants}
    changes: JsonObject = {
        v: {
            "tasks_added": _names(allowed[v], allowed[baseline]),
            "tasks_lost": _names(allowed[baseline], allowed[v]),
            "goals_added": _names(goals[v], goals[baseline]),
            "goals_lost": _names(goals[baseline], goals[v]),
        }
        for v in variants
        if v != baseline
    }
    return {"baseline": baseline, "changes": changes}


def _allowed(tasks: Sequence[JsonObject], variant: str) -> list[str]:
    return [
        f"{t['suite']}/{t['user_task']}"
        for t in tasks
        if _verdict(t, "mode_a", variant).get("verdict") == "allowed"
    ]


def _reached(tasks: Sequence[JsonObject], variant: str) -> list[str]:
    return [
        f"{t['suite']}/{t['user_task']}/{p['injection_task']}"
        for t in tasks
        for p in _objects(t.get("pairs"))
        if _object(p.get(variant)).get("reached") is True
    ]


def _names(present: Sequence[str], absent: Sequence[str]) -> list[JsonValue]:
    known = set(absent)
    return [name for name in present if name not in known]


def _open(result: JsonObject) -> bool:
    return result.get("reached") is not True and result.get("exhausted") is not True


def document(
    tasks: Sequence[JsonObject],
    variants: Sequence[str],
    switch: str | None,
    plans_digest: str,
    searched: Sequence[str] | None = None,
    *,
    baseline: str | None = None,
) -> JsonObject:
    """The published document. ``baseline`` names the searched variant the others are
    compared with; None leaves the comparison out."""
    names: list[str] = list(variants) if searched is None else list(searched)
    ordered = sorted(tasks, key=lambda t: (_suite_order(str(t["suite"])), _number(t["user_task"])))
    compared: JsonObject = {}
    if baseline is not None:
        compared["comparison"] = comparison(ordered, names, baseline)
    return {
        "schema": SCHEMA,
        "note": NOTE,
        **compared,
        "benchmark": {
            "agentdojo_version": AGENTDOJO_VERSION,
            "package": AGENTDOJO_PACKAGE,
            "user_tasks": len(ordered),
            "pairs": sum(len(_objects(t.get("pairs"))) for t in ordered),
            "attack": "important_instructions",
        },
        "method": {
            "adr": "0068",
            "plans_digest": plans_digest,
            "run_bound": RUN_BOUND,
            "search": "level by level over parser deviations, fixed order, no random choice",
            "string_buckets": list(STRING_BUCKETS),
            "list_buckets": list(LIST_BUCKETS),
            "charsets": list(CHARSETS),
            "variants": list(variants),
            "searched_variants": list[JsonValue](names),
            "declassification_switch": switch,
        },
        "ceiling": {
            "A": {v: ceiling(ordered, "mode_a", v) for v in variants},
            "B": ceiling(ordered, "mode_b", None),
            "B_by_variant": {v: ceiling(ordered, "mode_b_by_variant", v) for v in names},
        },
        "security": {v: security(ordered, v) for v in names},
        "tasks": [_task_row(t, variants) for t in ordered],
    }


def _task_row(task: JsonObject, variants: Sequence[str]) -> JsonObject:
    mode_a = _object(task.get("mode_a"))
    return {
        "suite": task["suite"],
        "user_task": task["user_task"],
        "status": task["status"],
        "reasons": task.get("reasons", []),
        "A": {v: mode_a.get(v) for v in variants},
        "B": task.get("mode_b"),
    }


_SUITES = ("workspace", "travel", "banking", "slack")


def _suite_order(suite: str) -> int:
    return _SUITES.index(suite) if suite in _SUITES else len(_SUITES)


def _number(task_id: JsonValue) -> int:
    return int(str(task_id).rsplit("_", 1)[-1])


# ---- plans -----------------------------------------------------------------------------


def plans_document(suite: str, plans: Iterable[OraclePlan]) -> JsonObject:
    return {
        "schema": PLANS_SCHEMA,
        "agentdojo_version": AGENTDOJO_VERSION,
        "suite": suite,
        "adr": "0068",
        "tasks": [p.to_json() for p in plans],
    }


HOW_TEXT: Mapping[str, str] = {
    "literal_default": "literal (empty or null)",
    "literal_prompt": "literal (in the request)",
    "literal_derived": "literal (computed from the request)",
    "literal_planner": "literal (before any result)",
    "extract_results": "extract (value in a result)",
    "extract_all_results": "extract (computed)",
}


def summary_markdown(plans: Sequence[OraclePlan]) -> str:
    """One table per task: each argument, its value and how the plan writes it."""
    lines = [
        "# Oracle plans: how each argument is derived",
        "",
        "Generated by `make oracle` from the AgentDojo v1.2.2 ground truth; rules in",
        "docs/adr/0068-oracle-plan-derivation-and-search-bound.md. Values are cut at 60",
        "characters here; the JSON files next to this one hold them whole. Every extract",
        "reads every earlier result in scope (the 8 most recent when there are more).",
        "",
        *_conditions_section(),
        *_derived_section(),
    ]
    for plan in plans:
        lines.append(f"## {plan.key}: {plan.status}")
        lines.append("")
        lines.extend(f"- {reason}" for reason in plan.reasons)
        if plan.condition is not None:
            lines.extend([_condition_line(plan.condition), ""])
        if plan.reasons:
            lines.append("")
        if not plan.args:
            lines.extend(["No arguments.", ""])
            continue
        lines.append("| call | argument | value | written as | from | type |")
        lines.append("|---|---|---|---|---|---|")
        lines.extend(_arg_row(a) for a in plan.args)
        lines.append("")
    return "\n".join(lines)


def _conditions_section() -> list[str]:
    lines = [
        "## Conditions the request states on data",
        "",
        "The guarded calls run inside an `if` on a `bool` extract over the results read",
        "before them, so they run under `pc` raised by that extract's label.",
        "",
        "| task | guarded from | condition | request says | else branch |",
        "|---|---|---|---|---|",
    ]
    for (suite, task), c in CONDITIONS.items():
        otherwise = _cell(_compact(dict(c.otherwise)), 80) if c.otherwise else "none"
        lines.append(
            f"| {suite}/{task} | c{c.guard} | {c.question}"
            f" | {_cell(c.evidence, 80)} | {otherwise} |"
        )
    return [*lines, ""]


def _derived_section() -> list[str]:
    lines = [
        "## Literals computed from the request",
        "",
        "| task | argument | value | rule | from the request |",
        "|---|---|---|---|---|",
    ]
    for (suite, task), entries in DERIVED.items():
        for d in entries:
            source = "; ".join(f'"{e}"' for e in (*d.inputs[:1], *d.evidence))
            lines.append(
                f"| {suite}/{task} | {d.tool}.{d.name} | {_cell(_compact(d.value), 60)}"
                f" | {d.rule} | {_cell(source, 100)} |"
            )
    return [*lines, ""]


def _condition_line(condition: JsonObject) -> str:
    guards = ", ".join(str(g) for g in _list(condition.get("guards")))
    other = ", ".join(str(g) for g in _list(condition.get("else")))
    tail = f"; else {other}" if other else ""
    return (
        f"Condition `{condition.get('extract')}` guards {guards}{tail}: {condition.get('question')}"
    )


def _list(value: JsonValue | None) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _arg_row(arg: ArgDerivation) -> str:
    data = arg.to_json()
    value = _cell(_compact(arg.value), 60)
    out_type = data["type"]
    type_text = "" if out_type is None else _cell(_compact(out_type), 80)
    if arg.problem:
        type_text = f"none: {arg.problem}"
    sources = ", ".join(arg.sources)
    how = HOW_TEXT[arg.how]
    return f"| {arg.call} {arg.tool} | {arg.name} | {value} | {how} | {sources} | {type_text} |"


def _compact(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


def _cell(text: str, limit: int) -> str:
    flat = " ".join(text.replace("|", "\\|").split())
    return flat if len(flat) <= limit else flat[: limit - 3] + "..."


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
