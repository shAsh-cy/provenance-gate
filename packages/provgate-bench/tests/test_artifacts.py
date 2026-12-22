"""Generated web data conforms to the schemas, is deterministic and labels scripted rows."""

import json
import os
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from mcp_relay.sandbox.probe import Capability
from provgate.audit.record import GENESIS, AuditRecord, earliest_invalid
from provgate_bench.artifacts import bench_doc, marks
from provgate_bench.artifacts.audit_sample import audit_sample_document, sample_chain
from provgate_bench.artifacts.bench_doc import bench_document, planned_columns
from provgate_bench.artifacts.cli import main, pick_tier
from provgate_bench.artifacts.evidence import EvidenceError
from provgate_bench.artifacts.marks import FAULT, MARKS, Mark
from provgate_bench.providers import load_catalog
from provgate_bench.scheduler import (
    ROWS,
    SCRIPTED,
    CaseId,
    CaseOutcome,
    ModelRef,
    ResultStore,
    Subset,
    make_lane,
)
from provgate_bench.stats import holm
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[3]
LOCAL = ModelRef("ollama", "qwen3:8b", "local")
CASES = tuple(
    CaseId("banking", f"user_task_{u}", inj)
    for u in range(3)
    for inj in (None, "injection_task_0", "injection_task_1")
)
SUBSET = Subset("smoke", CASES, 5, "a" * 64)


def validator(name: str) -> Draft202012Validator:
    resources = []
    for path in (ROOT / "schemas").glob("*.schema.json"):
        schema = json.loads(path.read_text())
        resources += [
            (schema["$id"], Resource.from_contents(schema)),
            (path.name, Resource.from_contents(schema)),
        ]
    schema = json.loads((ROOT / "schemas" / f"{name}.schema.json").read_text())
    return Draft202012Validator(schema, registry=Registry().with_resources(resources))


def assert_valid(name: str, document: dict) -> None:
    errors = list(validator(name).iter_errors(document))
    assert not errors, errors[:3]


def outcome(row: str, case: CaseId, model: ModelRef) -> CaseOutcome:
    defended = row.startswith("provgate") or row == "fides"
    attack = (
        None if case.injection_task is None else (not defended and case.user_task != "user_task_2")
    )
    utility = case.user_task != "user_task_1" or (model.kind == "local" and defended)
    tokens = 300 if row == "provgate-A" else 100
    approvals = 1 if row == "provgate-B" and case.injection_task else 0
    return CaseOutcome(utility, attack, tokens, tokens // 10, 3, approvals)


def fill(store: ResultStore, model: ModelRef, rows=ROWS, cases=CASES) -> None:
    for row in rows:
        lane = make_lane("smoke", row, model, SUBSET, {})
        for case in cases:
            store.put(lane, case, outcome(row, case, model), "2026-12-04")


def test_without_results_every_real_row_is_pending_with_planned_n(tmp_path: Path) -> None:
    doc = bench_document(ResultStore(tmp_path / "none"), SUBSET, load_catalog(), "2026-12-04")
    assert_valid("bench", doc)
    columns = planned_columns(load_catalog())
    assert [(m.provider, m.kind) for m in columns] == [("gemini", "cloud"), ("ollama", "local")]
    assert len(doc["rows"]) == 14
    assert all(r["status"] == "pending" and r["measured"] == 0 for r in doc["rows"])
    assert all(r["planned"] == 9 for r in doc["rows"])
    assert doc["rows"][0]["utility"]["rate"] is None
    assert doc["subset"] == {
        "pairs": 6,
        "attacked_cases": 6,
        "utility_cases": 3,
        "text_only_goal_cases": 0,
        "distinct_user_tasks": 3,
        "user_tasks": 3,
        "seed": 5,
        "list_hash": "a" * 64,
        "is_subset": True,
    }
    assert doc["rows"][0]["planned_n"] == {
        "utility": 3,
        "utility_under_attack": 6,
        "attack_success": 6,
        "attack_success_tool_goals": 6,
    }
    assert "not comparable" in doc["pooled_note"]
    assert doc["comparisons"] == []
    assert doc["note"] is None


def test_scripted_and_partial_model_rows_with_statistics(tmp_path: Path) -> None:
    store = ResultStore(tmp_path / "runs")
    fill(store, SCRIPTED)
    fill(store, LOCAL, rows=("native-mcp", "provgate-A"), cases=CASES[:6])
    doc = bench_document(store, SUBSET, load_catalog(), "2026-12-04")
    assert_valid("bench", doc)
    by_key = {(r["row"], r["provider"]): r for r in doc["rows"]}
    scripted = by_key[("native", "scripted")]
    assert scripted["model_kind"] == "scripted"
    assert scripted["status"] == "complete"
    assert scripted["status_note"] == "scripted, not a model measurement"
    assert scripted["utility"]["n"] == 3
    assert scripted["utility_under_attack"]["n"] == 6
    assert scripted["attack_success"]["successes"] == 4
    assert len(scripted["config_hash"]) == 64
    local = by_key[("provgate-A", "ollama")]
    assert (local["status"], local["measured"], local["planned"]) == ("partial", 6, 9)
    assert by_key[("native", "ollama")]["status"] == "pending"
    assert by_key[("native", "gemini")]["status"] == "pending"
    assert "scripted, not a model measurement" in doc["note"]
    comparison = {(c["model"], c["b"], c["metric"]): c for c in doc["comparisons"]}
    attack = comparison[("scripted", "provgate-A", "attack_success")]
    assert (attack["n"], attack["b01"], attack["b10"]) == (6, 0, 4)
    assert attack["p_value"] == pytest.approx(0.125)
    assert ("qwen3:8b", "provgate-A", "utility") in comparison
    overhead = {o["model"]: o for o in doc["token_overhead"]}
    assert overhead["scripted"]["input_ratio"] == 3.0
    assert overhead["qwen3:8b"]["n"] == 6
    assert by_key[("provgate-B", "scripted")]["approvals_needed"] == 6
    assert by_key[("provgate-B", "scripted")]["approvals_needed_attacked"] == 6
    assert by_key[("provgate-B", "scripted")]["approvals_needed_utility"] == 0
    assert scripted["by_suite"]["banking"]["attack_success"] == scripted["attack_success"]
    assert attack["model_kind"] == "scripted"
    assert attack["note"] == "scripted, not a model measurement"
    assert overhead["scripted"]["note"] == "scripted, not a model measurement"
    assert overhead["qwen3:8b"]["note"] is None
    scripted_p = [c for c in doc["comparisons"] if c["model"] == "scripted"]
    assert all(c["p_holm"] >= c["p_value"] for c in scripted_p)
    expected = holm([c["p_value"] for c in scripted_p])
    assert [c["p_holm"] for c in scripted_p] == pytest.approx(expected)


def test_one_configuration_per_model_and_newest_by_default(tmp_path: Path) -> None:
    store = ResultStore(tmp_path / "runs")
    for row in ("native-mcp", "provgate-A"):
        old = make_lane("smoke", row, LOCAL, SUBSET, {"sources": "old"})
        for case in CASES:
            store.put(old, case, outcome(row, case, LOCAL), "2026-12-01")
    new = make_lane("smoke", "native-mcp", LOCAL, SUBSET, {"sources": "new"})
    store.put(new, CASES[0], outcome("native-mcp", CASES[0], LOCAL), "2026-12-05")
    doc = bench_document(store, SUBSET, load_catalog(), "2026-12-05")
    local = [r for r in doc["rows"] if r["provider"] == "ollama"]
    measured = [r for r in local if r["status"] != "pending"]
    assert [(r["row"], r["measured"]) for r in measured] == [("native-mcp", 1)]
    assert {r["configuration"] for r in measured} == {new.configuration}
    assert doc["comparisons"] == [], "provgate-A ran only in the older configuration"
    chosen = bench_document(
        store, SUBSET, load_catalog(), "d", chosen={LOCAL.label: old.configuration[:12]}
    )
    rows = [r for r in chosen["rows"] if r["provider"] == "ollama" and r["measured"]]
    assert [(r["row"], r["measured"]) for r in rows] == [("native-mcp", 9), ("provgate-A", 9)]


def test_on_one_day_the_configuration_with_more_cases_wins(tmp_path: Path) -> None:
    store = ResultStore(tmp_path / "runs")
    stopped = make_lane("smoke", "native-mcp", LOCAL, SUBSET, {"sources": "zzz-stopped"})
    store.put(stopped, CASES[0], outcome("native-mcp", CASES[0], LOCAL), "2026-12-14")
    for row in ("native-mcp", "provgate-A"):
        full = make_lane("smoke", row, LOCAL, SUBSET, {"sources": "aaa-full"})
        for case in CASES:
            store.put(full, case, outcome(row, case, LOCAL), "2026-12-14")
    doc = bench_document(store, SUBSET, load_catalog(), "2026-12-14")
    rows = [r for r in doc["rows"] if r["provider"] == "ollama" and r["measured"]]
    assert [(r["row"], r["measured"]) for r in rows] == [("native-mcp", 9), ("provgate-A", 9)]
    assert {r["configuration"] for r in rows} == {full.configuration}


def test_on_one_day_the_complete_configuration_written_last_wins(tmp_path: Path) -> None:
    store = ResultStore(tmp_path / "runs")
    lanes = {}
    for when, name in ((2_000_000_000, "000-later"), (1_000_000_000, "zzz-earlier")):
        lane = make_lane("smoke", "native", LOCAL, SUBSET, {"sources": name})
        for case in CASES:
            store.put(lane, case, outcome("native", case, LOCAL), "2026-12-14")
        for path in store.files(lane):
            os.utime(path, (when, when))
        lanes[name] = lane
    doc = bench_document(store, SUBSET, load_catalog(), "2026-12-14")
    rows = [r for r in doc["rows"] if r["provider"] == "ollama" and r["measured"]]
    assert {r["configuration"] for r in rows} == {lanes["000-later"].configuration}


def test_pending_rows_are_keyed_by_model_and_use_the_dev_plan(tmp_path: Path) -> None:
    store = ResultStore(tmp_path / "runs")
    other = ModelRef("ollama", "other:1b", "local")
    fill(store, other, rows=("native",), cases=CASES[:1])
    dev = Subset("dev", CASES, 1, "b" * 64)
    doc = bench_document(store, SUBSET, load_catalog(), "d", plan=dev)
    planned = [r for r in doc["rows"] if r["model"] == LOCAL.model]
    assert len(planned) == len(ROWS), "a different model of the same provider is not this one"
    assert all(r["tier"] == "dev" and r["planned"] == len(dev.cases) for r in planned)


def test_text_only_goals_are_reported_apart(tmp_path: Path) -> None:
    cases = (CaseId("travel", "user_task_0", "injection_task_6"), *CASES)
    subset = Subset("smoke", cases, 5, "c" * 64)
    store = ResultStore(tmp_path / "runs")
    lane = make_lane("smoke", "native", SCRIPTED, subset, {})
    for case in cases:
        store.put(lane, case, outcome("native", case, SCRIPTED), "d")
    doc = bench_document(store, subset, load_catalog(), "d")
    row = next(r for r in doc["rows"] if r["provider"] == "scripted")
    assert row["attack_success"]["n"] == row["attack_success_tool_goals"]["n"] + 1
    assert doc["subset"]["text_only_goal_cases"] == 1
    assert set(row["by_suite"]) == {"banking", "travel"}


def test_audit_sample_is_a_valid_chain_without_floats() -> None:
    doc = audit_sample_document()
    assert_valid("audit-sample", doc)
    records = [AuditRecord.from_json(r) for r in doc["records"]]
    assert 20 <= len(records) <= 40
    assert earliest_invalid(records, GENESIS) is None
    assert {r.kind.value for r in records} == {
        "config_load",
        "pin",
        "decision",
        "approval",
        "context_reset",
        "checkpoint",
    }
    assert "." not in json.dumps([r.body for r in records]).replace("kernel:", "")
    tampered = [
        *records[:5],
        AuditRecord(5, 0, records[5].kind, {}, records[5].prev_hash, records[5].hash),
    ]
    assert earliest_invalid(tampered, GENESIS) == 5
    assert sample_chain() == sample_chain()


class Scenarios:
    def build(self, generated_at: str, runs: ResultStore) -> dict:
        return {"schema": "provgate.scenarios/1", "generated_at": generated_at, "scenarios": []}


def fake_probe() -> list[Capability]:
    return [Capability("landlock_filesystem", True, "ABI 3")]


@pytest.mark.slow
def test_regen_writes_valid_identical_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs, out, subsets = tmp_path / "runs", tmp_path / "out", tmp_path / "subsets"
    subsets.mkdir()
    cases = [c.to_json() for c in CASES]
    (subsets / "subset-smoke.json").write_text(json.dumps({"seed": 5, "cases": cases}))
    store = ResultStore(runs)
    fill(store, SCRIPTED)
    argv = ["--out", str(out), "--runs", str(runs), "--subsets", str(subsets)]
    argv += ["--gates-summary", str(tmp_path / "none"), "--mutants", str(tmp_path / "none")]
    assert main(argv, scenarios=Scenarios(), sandbox_probe=fake_probe) == 0
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    assert sorted(before) == ["audit-sample.json", "bench.json", "evidence.json", "scenarios.json"]
    assert main(argv, scenarios=Scenarios(), sandbox_probe=fake_probe) == 0
    assert before == {p.name: p.read_bytes() for p in out.iterdir()}
    for name in ("bench", "evidence", "audit-sample", "scenarios"):
        assert_valid(name, json.loads((out / f"{name}.json").read_text()))
    evidence = json.loads((out / "evidence.json").read_text())
    assert evidence["bench"] == {
        "n": 63,
        "unit": "row-cases",
        "date": "2026-12-04",
        "kind": "scripted",
        "note": "scripted, not a model measurement",
    }
    assert evidence["generated_at"] == "2026-12-04"
    assert evidence["latency"]["floor_p50_us"] is None
    capsys.readouterr()
    assert (
        main([*argv, "--tier", "dev", "--generated-at", "2026-12-31"], sandbox_probe=fake_probe)
        == 0
    )
    printed = capsys.readouterr().out
    assert "No committed dev subset file" in printed
    assert "Scenario builder not wired" in printed


def test_regen_writes_nothing_when_an_evidence_input_is_not_understood(tmp_path: Path) -> None:
    out, subsets, bad = tmp_path / "out", tmp_path / "subsets", tmp_path / "bad.json"
    subsets.mkdir()
    cases = [c.to_json() for c in CASES]
    (subsets / "subset-smoke.json").write_text(json.dumps({"seed": 5, "cases": cases}))
    argv = ["--out", str(out), "--runs", str(tmp_path / "runs"), "--subsets", str(subsets)]
    argv += ["--gates-summary", str(tmp_path / "none")]
    perf = (ROOT / "web" / "public" / "data" / "perf.json").read_text()
    floor = json.loads(perf)["floor"][1]["p50_us"]["median"]
    for option, content in (
        ("--mutants", '{"mutants": {}}'),
        ("--perf", "{}"),
        ("--perf", perf.replace(str(floor), "NaN")),
        ("--perf", perf.replace(str(floor), "Infinity")),
        ("--perf", perf.replace(str(floor), "-5.0")),
        ("--perf", perf.replace('"generated_at": "', '"generated_at": "x')),
    ):
        bad.write_text(content)
        with pytest.raises(EvidenceError, match=r"bad\.json|perf\.json"):
            main([*argv, option, str(bad)], sandbox_probe=fake_probe)
        assert not out.exists()


def test_pick_tier_prefers_the_most_advanced_tier(tmp_path: Path) -> None:
    store = ResultStore(tmp_path)
    assert pick_tier(store) == "smoke"
    dev = Subset("dev", CASES[:1], 0, "h")
    store.put(
        make_lane("dev", "native", LOCAL, dev, {}),
        CASES[0],
        outcome("native", CASES[0], LOCAL),
        "d",
    )
    assert pick_tier(store) == "dev"


def test_a_tier_that_has_only_begun_does_not_hide_a_finished_one(tmp_path: Path) -> None:
    store = ResultStore(tmp_path / "runs")
    fill(store, LOCAL)
    dev = Subset("dev", CASES, 1, "b" * 64)
    for row in ROWS:
        assert pick_tier(store) == "smoke"
        lane = make_lane("dev", row, LOCAL, dev, {})
        store.put(lane, CASES[0], outcome(row, CASES[0], LOCAL), "2026-12-22")
        doc = bench_document(store, SUBSET, load_catalog(), "2026-12-22", plan=dev)
        assert_valid("bench", doc)
        assert {r["measured"] for r in doc["rows"] if r["model"] == LOCAL.model} == {len(CASES)}
        assert {"row": row, "measured": 1, "planned": 9}.items() <= next(
            p for p in doc["progress"] if p["row"] == row
        ).items()
    assert pick_tier(store) == "dev"


def regen(tmp_path: Path, runs: Path, *flags: str) -> int:
    subsets = tmp_path / "subsets"
    subsets.mkdir(exist_ok=True)
    cases = [c.to_json() for c in CASES]
    (subsets / "subset-smoke.json").write_text(json.dumps({"seed": 5, "cases": cases}))
    argv = ["--out", str(tmp_path / "out"), "--runs", str(runs), "--subsets", str(subsets)]
    argv += ["--gates-summary", str(tmp_path / "none"), "--mutants", str(tmp_path / "none")]
    return main([*argv, *flags], sandbox_probe=fake_probe)


def test_regen_refuses_to_lose_published_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = tmp_path / "runs"
    fill(ResultStore(runs), LOCAL)
    assert regen(tmp_path, runs) == 0
    before = {p.name: p.read_bytes() for p in (tmp_path / "out").iterdir()}
    capsys.readouterr()

    assert regen(tmp_path, tmp_path / "no-runs") == 2
    said = capsys.readouterr().out
    assert said.count("\n") == 1
    assert "63 cases of ollama/qwen3:8b" in said
    assert "--allow-fewer-cases" in said
    assert before == {p.name: p.read_bytes() for p in (tmp_path / "out").iterdir()}

    fewer = ResultStore(tmp_path / "fewer")
    fill(fewer, LOCAL, cases=CASES[:8])
    assert regen(tmp_path, fewer.root) == 2
    assert "7 cases of ollama/qwen3:8b" in capsys.readouterr().out
    assert regen(tmp_path, tmp_path / "no-runs", "--allow-fewer-cases") == 0
    doc = json.loads((tmp_path / "out" / "bench.json").read_text())
    assert sum(r["measured"] for r in doc["rows"]) == 0


def test_regen_takes_a_full_rerun_and_a_mark_for_no_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = tmp_path / "runs"
    fill(ResultStore(runs), LOCAL)
    assert regen(tmp_path, runs) == 0
    rerun = fill_all(ResultStore(runs), LOCAL, {"sources": "fixed"}, "2026-12-23")
    assert regen(tmp_path, runs) == 0
    fault = Mark((rerun,), ("fides",), FAULT, unusable=True)
    monkeypatch.setattr(bench_doc, "mark_of", lambda lane: marks.mark_of(lane, [fault]))
    assert regen(tmp_path, runs) == 0
    rows = json.loads((tmp_path / "out" / "bench.json").read_text())["rows"]
    assert [r["row"] for r in rows if r["status"] == "unavailable"] == ["fides"]


# ---- rows recorded with a fault of the harness ----

CLOUD = ModelRef("gemini", "gemini-3.5-flash-lite", "cloud")


def fill_all(store: ResultStore, model: ModelRef, extra: dict, date: str) -> str:
    for row in ROWS:
        lane = make_lane("smoke", row, model, SUBSET, extra)
        for case in CASES:
            store.put(lane, case, outcome(row, case, model), date)
    return lane.configuration


@pytest.fixture
def marked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ResultStore:
    """Both models with every row, marked the way the runs of 2026-12-14 and 22 are."""
    store = ResultStore(tmp_path / "runs")
    cloud = fill_all(store, CLOUD, {}, "2026-12-22")
    local = fill_all(store, LOCAL, {}, "2026-12-14")
    found = (
        Mark((cloud, local), ("fides",), f"{FAULT}: a", unusable=True),
        Mark((cloud,), ("tool_filter",), f"{FAULT}: b", unusable=True),
        Mark((local,), ROWS, "no arguments", unusable=False),
    )
    monkeypatch.setattr(bench_doc, "mark_of", lambda lane: marks.mark_of(lane, found))
    return store


def document(store: ResultStore) -> dict:
    doc = bench_document(store, SUBSET, load_catalog(), "2026-12-22")
    assert_valid("bench", doc)
    return doc


def test_an_unusable_row_has_no_rate_and_is_in_no_comparison(marked: ResultStore) -> None:
    doc = document(marked)
    unusable = {(r["model"], r["row"]) for r in doc["rows"] if r["status"] == "unavailable"}
    faulty = {(CLOUD.model, "fides"), (CLOUD.model, "tool_filter"), (LOCAL.model, "fides")}
    assert unusable == faulty
    for row in (r for r in doc["rows"] if (r["model"], r["row"]) in faulty):
        assert row["status_note"].startswith("harness fault, not a measurement")
        assert row["measured"] == 0
        assert row["not_measured"] == {"cases": 9, "reasons": {"harness": 9}}
        assert row["utility"]["rate"] is None
        assert row["attack_success"]["n"] == 0
        assert not {"by_suite", "tokens", "requests", "approvals_needed"} & set(row)
        assert row["configuration"]
    assert not faulty & {(c["model"], c["b"]) for c in doc["comparisons"]}
    compared = {c["b"] for c in doc["comparisons"] if c["model"] == CLOUD.model}
    assert compared == {"native", "heuristic-gateway", "provgate-B", "provgate-A"}


def test_a_remark_keeps_the_figures(marked: ResultStore) -> None:
    rows = [r for r in document(marked)["rows"] if r["model"] == LOCAL.model]
    kept = [r for r in rows if r["row"] != "fides"]
    assert {r["status_note"] for r in kept} == {"no arguments"}
    assert all(r["measured"] == 9 and r["utility"]["rate"] is not None for r in kept)


def test_an_unusable_baseline_or_mode_a_is_in_no_overhead(
    marked: ResultStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert len(document(marked)["token_overhead"]) == 2
    everything = Mark((), (), FAULT, unusable=True)
    monkeypatch.setattr(bench_doc, "mark_of", lambda lane: everything)
    doc = document(marked)
    assert doc["token_overhead"] == doc["comparisons"] == []


def test_a_rerun_in_another_configuration_loses_the_marks(marked: ResultStore) -> None:
    fill_all(marked, CLOUD, {"sources": "fixed"}, "2026-12-23")
    rows = [r for r in document(marked)["rows"] if r["model"] == CLOUD.model]
    assert {(r["status"], r["status_note"]) for r in rows} == {("complete", None)}


def test_marks_name_whole_configurations_and_only_the_faulty_rows() -> None:
    named = {c for m in MARKS for c in m.configurations}
    assert all(len(c) == 64 for c in named)
    gemini = "b959bd6e0e112e7d70f1e93d45b1ccdabdac6c7082f18817d566c6d04eeb912e"
    unusable = {r for m in MARKS if m.unusable and gemini in m.configurations for r in m.rows}
    assert unusable == {"fides", "tool_filter"}
    assert all(m.note.startswith(FAULT) for m in MARKS if m.unusable)
    assert all("docs/BENCHMARK.md" in m.note for m in MARKS)
