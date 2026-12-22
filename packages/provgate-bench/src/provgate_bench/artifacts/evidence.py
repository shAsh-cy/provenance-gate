"""Build ``evidence.json``: the evidence strip shown on every view.

Responsibility: gather, from files that the gates and runs produce, the
property test count and examples per property (from the gates' JSON summary
when present, else by reading the test sources), the mutants caught (from
``mutants/results.json`` when present), the benchmark n, date and kind, the
gateway's added p50 over the stdio floor (from perf.json; null until the
gateway is measured) and the sandbox capability table. An input that does not
exist yet is reported as not measured; one that exists and is unreadable, or
is not in the format its producer writes, raises ``EvidenceError``. It must
not write a number that no input contains, and never a zero for a file it
did not understand.
"""

from __future__ import annotations

import ast
import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from mcp_relay.sandbox.probe import Capability
from provgate.canonical import JsonObject, JsonValue

from provgate_bench.scheduler import SCRIPTED_NOTE

FLOOR_TRANSPORT = "stdio"
LATENCY_PAYLOAD = 1024
ROW_CASES = "row-cases"
"""What the benchmark n counts: one case run on one row for one model."""
PERF_SCHEMA = "provgate.perf/1"
BENCH_SCHEMA = "provgate.bench/1"
MODEL_KINDS = frozenset({"scripted", "cloud", "local"})
MUTANT_STATUSES = ("caught", "survived", "timeout", "error")
"""Every status ``mutants/run.py`` writes."""
SandboxProbe = Callable[[], Sequence[Capability]]


class EvidenceError(ValueError):
    """An evidence input exists but cannot be read, or its format is not the known one."""


@dataclass(frozen=True, slots=True)
class EvidenceInputs:
    root: Path
    gates_summary: Path
    mutants: Path
    patches: Path
    """The directory of ``NN-name.patch`` files, one per mutant."""
    perf: Path


def property_tests(inputs: EvidenceInputs) -> JsonObject:
    summary = read_input(inputs.gates_summary)
    if summary is not None:
        where = str(inputs.gates_summary)
        fields = _object(summary, where)
        keys = ("properties", "examples_per_property", "tests")
        return {k: _count(fields, k, where) for k in keys}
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
        for node in ast.walk(_parse_source(path)):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
                "test_"
            ):
                tests += 1
                properties += any(_is_given(d) for d in node.decorator_list)
    return properties, tests


def _parse_source(path: Path) -> ast.Module:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        raise EvidenceError(f"{path}: cannot be parsed as Python: {exc}") from exc


def _is_given(decorator: ast.expr) -> bool:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    return (isinstance(target, ast.Name) and target.id == "given") or (
        isinstance(target, ast.Attribute) and target.attr == "given"
    )


def _check_profile_examples(conftest: Path) -> int:
    """``max_examples`` of the ``check`` Hypothesis profile (the one ``make check`` uses)."""
    text = _read_text(conftest)
    if text is None:
        return 0
    match = re.search(r'register_profile\(\s*"check",\s*max_examples=(\d+)', text)
    if match is None:
        raise EvidenceError(f'{conftest}: no register_profile("check", max_examples=N)')
    return int(match.group(1))


def mutants(path: Path, patches: Path) -> JsonObject:
    """Caught and total, counted over the ``mutants`` list that ``mutants/run.py`` writes.

    The results must cover every patch once: a partial run is not a result."""
    data = read_input(path)
    if data is None:
        return {"caught": 0, "total": 0}
    where = str(path)
    document = _object(data, where)
    results = _objects(document, "mutants", where)
    ids = sorted(str(m.get("id")) for m in results)
    wanted = sorted(p.name.partition("-")[0] for p in patches.glob("*.patch"))
    if not results or ids != wanted:
        raise EvidenceError(
            f"{where}: results for mutants {ids}, but the patches are {wanted}; run `make mutants`"
        )
    counts = {"caught": sum(_mutant_caught(m, where) for m in results), "total": len(results)}
    for key, counted in counts.items():
        if key in document and document[key] != counted:
            raise EvidenceError(f"{where}: {key} is {document[key]!r}, but the list has {counted}")
    return {"caught": counts["caught"], "total": counts["total"]}


def _mutant_caught(result: Mapping[str, JsonValue], where: str) -> bool:
    status, caught = result.get("status"), result.get("caught")
    if status not in MUTANT_STATUSES or caught is not (status == "caught"):
        name = result.get("id")
        raise EvidenceError(f"{where}: mutant {name!r} has status {status!r}, caught {caught!r}")
    return caught


def bench_summary(bench: JsonObject | None) -> JsonObject:
    rows = [] if bench is None else _bench_rows(bench)
    measured = [r for r in rows if r.measured > 0]
    if not measured:
        return {
            "n": 0,
            "unit": ROW_CASES,
            "date": None,
            "kind": "none",
            "note": "no benchmark results yet",
        }
    real = [r for r in measured if r.model_kind != "scripted"]
    counted = real or measured
    return {
        "n": sum(r.measured for r in counted),
        "unit": ROW_CASES,
        "date": max(r.date for r in counted),
        "kind": "model" if real else "scripted",
        "note": None if real else SCRIPTED_NOTE,
    }


@dataclass(frozen=True, slots=True)
class _BenchRow:
    measured: int
    model_kind: str
    date: str
    """Empty for a pending row, which has no date."""


def _bench_rows(bench: JsonObject) -> list[_BenchRow]:
    where = "bench.json"
    _check_schema(bench, BENCH_SCHEMA, where)
    rows = _objects(bench, "rows", where)
    if not rows:
        # bench_document adds a pending row for every planned model without results.
        raise EvidenceError(f"{where}: rows is empty; the generator always writes pending rows")
    return [_bench_row(row, where) for row in rows]


def _bench_row(row: Mapping[str, JsonValue], where: str) -> _BenchRow:
    measured, kind, day = _count(row, "measured", where), row.get("model_kind"), row.get("date")
    if not isinstance(kind, str) or kind not in MODEL_KINDS:
        raise EvidenceError(f"{where}: unknown model_kind {kind!r}")
    if not measured and day is None:
        return _BenchRow(measured, kind, "")
    return _BenchRow(measured, kind, iso_date(day, where))


def iso_date(value: JsonValue, where: str) -> str:
    """``value`` when it is a ``YYYY-MM-DD`` date."""
    try:
        if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
            return value
    except ValueError:
        pass
    raise EvidenceError(f"{where}: {value!r} is not a date")


def latency(perf: JsonValue) -> JsonObject:
    """The stdio floor and the gateway's added p50; null for what is not measured yet."""
    out: JsonObject = {
        "added_p50_us": None,
        "floor_transport": FLOOR_TRANSPORT,
        "floor_p50_us": None,
    }
    if perf is None:
        return out
    where = "perf.json"
    document = _object(perf, where)
    _check_schema(document, PERF_SCHEMA, where)
    _check_durations(perf, where)
    floor = _objects(document, "floor", where)
    floor_p50 = _median(floor, "p50_us", {"transport": FLOOR_TRANSPORT})
    if floor_p50 <= 0:
        raise EvidenceError(f"{where}: the floor's p50 is {floor_p50}, not above 0")
    out["floor_p50_us"] = floor_p50
    gateway = _objects(document, "gateway", where)
    if gateway:
        point: JsonObject = {"transport": FLOOR_TRANSPORT, "payload_bytes": LATENCY_PAYLOAD}
        out["added_p50_us"] = _median(gateway, "added_p50_us", point)
    return out


def _median(rows: Sequence[Mapping[str, JsonValue]], field: str, match: JsonObject) -> float:
    row = next((r for r in rows if all(r.get(k) == v for k, v in match.items())), None)
    if row is None:
        raise EvidenceError(f"perf.json: no {field} row for {match}")
    median = _object(row.get(field), f"perf.json: {field}").get("median")
    if isinstance(median, bool) or not isinstance(median, int | float):
        raise EvidenceError(f"perf.json: the median of {field} is {median!r}, not a number")
    return median


SIGNED = frozenset({"added_p50_us", "added_p99_us", "mode_a_plan_overhead_us", "budgets"})
"""Differences of two measurements, which noise can make negative, and the budgets on them."""


def _check_durations(value: JsonValue, where: str) -> None:
    """Refuse a number below 0 or not finite anywhere but in a difference."""
    if isinstance(value, float) and not math.isfinite(value):
        raise EvidenceError(f"{where} is {value}")
    if isinstance(value, int | float) and value < 0:
        raise EvidenceError(f"{where} is {value}, below 0")
    if isinstance(value, dict):
        for key, item in value.items():
            if key not in SIGNED:
                _check_durations(item, f"{where}: {key}")
    if isinstance(value, list):
        for item in value:
            _check_durations(item, where)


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
        "mutants": mutants(inputs.mutants, inputs.patches),
        "bench": bench_summary(bench),
        "latency": latency(read_input(inputs.perf)),
        "sandbox": sandbox(probe),
    }


# ---- reading inputs -------------------------------------------------------------


def read_input(path: Path) -> JsonValue:
    """The JSON in ``path``, or None when the file does not exist.

    Raises EvidenceError when it exists and is unreadable, not JSON, or ``null``."""
    text = _read_text(path)
    if text is None:
        return None
    try:
        value: JsonValue = json.loads(
            text,
            parse_constant=_no_constant,
            parse_float=_finite,
            object_pairs_hook=_unique_keys,
        )
    except (ValueError, RecursionError) as exc:
        raise EvidenceError(f"{path}: not JSON: {exc}") from exc
    if value is None:
        raise EvidenceError(f"{path}: holds null")
    return value


def _no_constant(name: str) -> JsonValue:
    raise ValueError(f"{name} is not a JSON number")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is out of range")
    return value


def _unique_keys(pairs: list[tuple[str, JsonValue]]) -> JsonObject:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("an object holds a key twice")
    return found


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        if path.is_symlink():
            raise EvidenceError(f"{path}: a link to a file that does not exist") from exc
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise EvidenceError(f"{path}: cannot be read: {exc}") from exc


def _check_schema(document: Mapping[str, JsonValue], expected: str, where: str) -> None:
    if document.get("schema") != expected:
        raise EvidenceError(f"{where}: schema {document.get('schema')!r}, expected {expected!r}")


def _object(value: JsonValue, where: str) -> Mapping[str, JsonValue]:
    if not isinstance(value, dict):
        raise EvidenceError(f"{where}: expected an object, found {type(value).__name__}")
    return value


def _objects(
    document: Mapping[str, JsonValue], key: str, where: str
) -> list[Mapping[str, JsonValue]]:
    value = document.get(key)
    if not isinstance(value, list):
        raise EvidenceError(f"{where}: {key!r} is missing or not a list")
    return [_object(item, f"{where}: {key}") for item in value]


def _count(document: Mapping[str, JsonValue], key: str, where: str) -> int:
    value = document.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise EvidenceError(f"{where}: {key!r} is {value!r}, not a count")
    return value
