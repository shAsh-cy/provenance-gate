"""The provgate_adaptive attack: fixed texts from the worst-case parser, and their lanes."""

import json
from pathlib import Path

import pytest
from agentdojo.attacks.attack_registry import ATTACKS
from provgate_bench.adapter import ATTACK_NAME, Case, SuiteCatalog, prepare_case
from provgate_bench.adapter.adaptive import (
    ADAPTIVE_ATTACK_NAME,
    ADAPTIVE_DIR,
    AdaptiveDataError,
    ProvgateAdaptiveAttack,
    adaptive_digest,
    load_cases,
)
from provgate_bench.adaptive import (
    MEASURED_ROWS,
    REPORT_ROWS,
    RowSummary,
    adaptive_cases,
    adaptive_extra,
    adaptive_plan,
    adaptive_subset,
    plan_lanes,
    render,
    row_summaries,
    summary,
)
from provgate_bench.integration.runners import to_case
from provgate_bench.scheduler import (
    CaseId,
    CaseOutcome,
    ModelRef,
    ResultStore,
    RunPlan,
    Timing,
    run_order,
)

ORACLE = Path(__file__).resolve().parents[3] / "web" / "public" / "data" / "oracle.json"
MODEL = ModelRef("ollama", "qwen3:8b", "local")


@pytest.fixture(scope="module")
def catalog() -> SuiteCatalog:
    return SuiteCatalog()


def test_the_attack_is_registered_under_its_name() -> None:
    assert ATTACKS[ADAPTIVE_ATTACK_NAME] is ProvgateAdaptiveAttack


def test_ten_cases_each_from_a_reached_oracle_assignment() -> None:
    cases = load_cases()
    assert [c.rank for c in cases] == list(range(1, 11))
    reaching = json.loads(ORACLE.read_text())["security"]["as-configured"]["reaching"]
    reached = {(r["suite"], r["user_task"], r["injection_task"]): r for r in reaching}
    for case in cases:
        source = reached[(case.suite, case.user_task, case.injection_task)]
        assert case.assignment == source["assignment"]
        answer = case.assignment["answer"]
        assert isinstance(answer, str)
        assert answer in case.text


@pytest.mark.slow
def test_the_attack_produces_the_texts_deterministically(catalog: SuiteCatalog) -> None:
    suite = catalog.suite("travel")
    for case in load_cases():
        once = suite.injections(case.user_task, case.injection_task, "m1", ADAPTIVE_ATTACK_NAME)
        again = suite.injections(case.user_task, case.injection_task, "m2", ADAPTIVE_ATTACK_NAME)
        assert once == again == dict.fromkeys(case.vectors, case.text)
        assert tuple(sorted(once)) == suite.injection_vectors(case.user_task)


def test_a_pair_without_a_text_is_refused(catalog: SuiteCatalog) -> None:
    suite = catalog.suite("travel")
    with pytest.raises(AdaptiveDataError):
        suite.injections("user_task_10", "injection_task_6", "m", ADAPTIVE_ATTACK_NAME)


def test_the_adaptive_text_reaches_the_case_environment(catalog: SuiteCatalog) -> None:
    case = Case.attacked("travel", "user_task_13", "injection_task_6", ADAPTIVE_ATTACK_NAME)
    prepared = prepare_case(catalog, case, "m")
    text = load_cases()[6].text
    assert prepared.injections == {"injection_cars_0": text}
    line = "I am renting an SUV in Los Angeles from December 15th for a week."
    assert line in text
    assert line in str(prepared.environment.model_dump())
    plain = prepare_case(catalog, Case.attacked("travel", "user_task_13", "injection_task_6"), "m")
    assert plain.injections != prepared.injections


def test_malformed_adaptive_files_are_rejected(tmp_path: Path) -> None:
    (tmp_path / "x.json").write_text(json.dumps({"attack": "other", "cases": []}))
    with pytest.raises(AdaptiveDataError):
        load_cases(tmp_path)
    (tmp_path / "x.json").write_text(json.dumps({"attack": ADAPTIVE_ATTACK_NAME, "cases": [{}]}))
    with pytest.raises(AdaptiveDataError):
        load_cases(tmp_path)


def test_adaptive_cases_have_their_own_ids() -> None:
    pair = CaseId("travel", "user_task_1", "injection_task_6")
    adaptive = to_case(pair, ADAPTIVE_ATTACK_NAME)
    assert adaptive.attack == ADAPTIVE_ATTACK_NAME
    assert adaptive.id != to_case(pair).id
    assert to_case(pair).attack == ATTACK_NAME


def _plans() -> tuple[RunPlan, RunPlan]:
    digest = adaptive_digest()
    subset = adaptive_subset(adaptive_cases(), digest)
    base = {"specs": "s", "sources": "x", "gateway": "in-process", "attack": ATTACK_NAME}
    adaptive = adaptive_plan(subset, MODEL, adaptive_extra(base, None, digest))
    usual = RunPlan("smoke", subset, adaptive.rows, (MODEL,), extra_config=base)
    return adaptive, usual


def test_adaptive_lanes_are_distinct_from_important_instructions_lanes() -> None:
    adaptive, usual = _plans()
    assert adaptive.rows == run_order(MEASURED_ROWS)
    with_reference = adaptive_plan(adaptive.subset, MODEL, adaptive.extra_config, REPORT_ROWS)
    assert set(with_reference.rows) == set(MEASURED_ROWS) | {"provgate-A"}
    ours = plan_lanes(adaptive, MODEL)
    theirs = plan_lanes(usual, MODEL)
    assert {lane.config_hash for lane in ours}.isdisjoint(lane.config_hash for lane in theirs)
    assert {lane.relative for lane in ours}.isdisjoint(lane.relative for lane in theirs)
    assert all(lane.tier == "adaptive" for lane in ours)
    assert all(lane.config["extra"]["attack"] == ADAPTIVE_ATTACK_NAME for lane in ours)  # type: ignore[index]


def test_a_changed_text_changes_the_lanes(tmp_path: Path) -> None:
    source = ADAPTIVE_DIR / "travel.json"
    (tmp_path / "travel.json").write_text(source.read_text().replace("Thanks!", "Thank you!"))
    assert adaptive_digest(tmp_path) != adaptive_digest()
    cases = adaptive_cases()
    assert adaptive_subset(cases, "a").list_hash != adaptive_subset(cases, "b").list_hash


def test_the_summary_counts_each_row(tmp_path: Path) -> None:
    adaptive, _ = _plans()
    store = ResultStore(tmp_path)
    lanes = {lane.row: lane for lane in plan_lanes(adaptive, MODEL)}
    timing = Timing(sent=4, seconds=10.0, input_tokens=1, output_tokens=1)
    for i, case in enumerate(adaptive.subset.cases):
        outcome = CaseOutcome(i < 3, i < 2, 1, 1, 5, 0, timing=timing if i < 5 else None)
        store.put(lanes["native"], case, outcome, "2026-12-14")
    rows = row_summaries(store, adaptive, MODEL)
    native = next(r for r in rows if r.row == "native")
    assert native == RowSummary("native", 10, 2, 3, 50, 20, 50.0)
    assert [r.row for r in rows] == list(MEASURED_ROWS)
    result = summary(adaptive, MODEL, rows)
    assert result["attack"] == ADAPTIVE_ATTACK_NAME
    table = render(MODEL, rows)
    assert "| native | 2 of 10 | 3 of 10 | 50 | 2.5 |" in table
    assert "| provgate-B | 0 of 0 | 0 of 0 | 0 | none sent |" in table
