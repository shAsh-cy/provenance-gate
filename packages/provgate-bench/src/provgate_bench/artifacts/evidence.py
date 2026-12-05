"""Build ``evidence.json``: the evidence strip shown on every view.

Responsibility: gather, from files that the gates and runs produce, the
property test count and examples per property (from the gates' JSON summary
when present, else by reading the test sources), the mutants caught (from
``mutants/results.json`` when present), the benchmark n, date and kind, the
gateway's added p50 over the stdio floor (from perf.json; null until the
gateway is measured) and the sandbox capability table. It must not write a
number that no input contains.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from mcp_relay.sandbox.probe import Capability
from provgate.canonical import JsonObject, JsonValue

from provgate_bench.scheduler import SCRIPTED_NOTE

FLOOR_TRANSPORT = "stdio"
LATENCY_PAYLOAD = 1024
ROW_CASES = "row-cases"
"""What the benchmark n counts: one case run on one row for one model."""
SandboxProbe = Callable[[], Sequence[Capability]]


@dataclass(frozen=True, slots=True)
class EvidenceInputs:
    root: Path
    gates_summary: Path
    mutants: Path
    perf: Path


def property_tests(inputs: EvidenceInputs) -> JsonObject:
    summary = _read_json(inputs.gates_summary)
    keys = ("properties", "examples_per_property", "tests")
    if isinstance(summary, dict) and all(isinstance(summary.get(k), int) for k in keys):
        return {k: summary[k] for k in keys}
    properties, tests = _scan_tests(sorted(inputs.root.glob("packages/*/tests/**/test_*.py")))
    return {
        "properties": properties,
        "examples_per_property": _check_profile_examples(inputs.root / "conftest.py"),
        "tests": tests,
    }


def _scan_tests(paths: Sequence[Path]) -> tuple[int, int]:
    """(functions decorated with Hypothesis ``given``, test functions), read from the sources."""
    properties = tests = 0
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
                "test_"
            ):
                tests += 1
                properties += any(_is_given(d) for d in node.decorator_list)
    return properties, tests


def _is_given(decorator: ast.expr) -> bool:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    return (isinstance(target, ast.Name) and target.id == "given") or (
        isinstance(target, ast.Attribute) and target.attr == "given"
    )


def _check_profile_examples(conftest: Path) -> int:
    """``max_examples`` of the ``check`` Hypothesis profile (the one ``make check`` uses)."""
    try:
        text = conftest.read_text(encoding="utf-8")
    except OSError:
        return 0
    match = re.search(r'register_profile\(\s*"check",\s*max_examples=(\d+)', text)
    return int(match.group(1)) if match else 0


def mutants(path: Path) -> JsonObject:
    data = _read_json(path)
    if isinstance(data, dict) and isinstance(data.get("caught"), int):
        total = data.get("total")
        return {"caught": data["caught"], "total": total if isinstance(total, int) else 0}
    if isinstance(data, list):
        caught = sum(1 for m in data if isinstance(m, dict) and m.get("caught") is True)
        return {"caught": caught, "total": len(data)}
    return {"caught": 0, "total": 0}


def bench_summary(bench: JsonObject | None) -> JsonObject:
    rows = bench.get("rows") if bench else None
    measured = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    measured = [r for r in measured if _measured(r) > 0]
    if not measured:
        return {
            "n": 0,
            "unit": ROW_CASES,
            "date": None,
            "kind": "none",
            "note": "no benchmark results yet",
        }
    real = [r for r in measured if r.get("model_kind") != "scripted"]
    kind = "model" if real else "scripted"
    counted = real or measured
    n = sum(_measured(r) for r in counted)
    dates = sorted(str(r["date"]) for r in counted if isinstance(r.get("date"), str))
    note = None if real else SCRIPTED_NOTE
    return {
        "n": n,
        "unit": ROW_CASES,
        "date": dates[-1] if dates else None,
        "kind": kind,
        "note": note,
    }


def _measured(row: JsonObject) -> int:
    value = row.get("measured")
    return value if isinstance(value, int) else 0


def latency(perf: JsonValue) -> JsonObject:
    out: JsonObject = {
        "added_p50_us": None,
        "floor_transport": FLOOR_TRANSPORT,
        "floor_p50_us": None,
    }
    if not isinstance(perf, dict):
        return out
    out["floor_p50_us"] = _median(perf.get("floor"), "p50_us", {"transport": FLOOR_TRANSPORT})
    out["added_p50_us"] = _median(
        perf.get("gateway"),
        "added_p50_us",
        {"transport": FLOOR_TRANSPORT, "payload_bytes": LATENCY_PAYLOAD},
    )
    return out


def _median(rows: JsonValue, field: str, match: JsonObject) -> JsonValue:
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and all(row.get(k) == v for k, v in match.items()):
            value = row.get(field)
            return value.get("median") if isinstance(value, dict) else None
    return None


def sandbox(probe: SandboxProbe) -> list[JsonValue]:
    return [
        {"protection": c.protection, "available": c.available, "detail": c.detail} for c in probe()
    ]


def evidence_document(
    inputs: EvidenceInputs, bench: JsonObject | None, probe: SandboxProbe, generated_at: str
) -> JsonObject:
    return {
        "schema": "provgate.evidence/1",
        "generated_at": generated_at,
        "property_tests": property_tests(inputs),
        "mutants": mutants(inputs.mutants),
        "bench": bench_summary(bench),
        "latency": latency(_read_json(inputs.perf)),
        "sandbox": sandbox(probe),
    }


def _read_json(path: Path) -> JsonValue:
    try:
        value: JsonValue = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value
