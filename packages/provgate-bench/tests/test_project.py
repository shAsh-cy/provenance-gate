"""The projection uses measured smoke numbers when they exist and labels estimates."""

import json
from pathlib import Path

import pytest
from provgate_bench.project import (
    ESTIMATE,
    FULL_CASES,
    SpeedSources,
    TierSize,
    days_needed,
    main,
    measured_per_row,
    per_case,
    price,
    project,
    render,
    row_wall_time,
    wall_time,
)
from provgate_bench.providers import Limits, Price, load_catalog
from provgate_bench.scheduler import (
    CaseId,
    CaseOutcome,
    ModelRef,
    ResultStore,
    StoredCase,
    Subset,
    Timing,
    make_lane,
)


def stored(requests: int, tokens_in: int = 0, tokens_out: int = 0) -> StoredCase:
    outcome = CaseOutcome(True, None, tokens_in, tokens_out, requests, 0)
    return StoredCase(CaseId("s", f"u{requests}"), outcome, "2026-12-04")


def test_no_measurement_falls_back_to_the_labelled_estimate() -> None:
    assert per_case([], []) is ESTIMATE
    assert "estimate, not measured" in ESTIMATE.source


def test_scripted_runs_give_requests_and_estimated_tokens() -> None:
    pc = per_case([stored(2), stored(4)], [])
    assert pc.requests == 3
    assert pc.input_tokens == 3 * 4000
    assert "tokens estimated" in pc.source


def test_model_runs_give_measured_tokens() -> None:
    model = [stored(2, 1000, 100)]
    pc = per_case(model, model)
    assert (pc.requests, pc.input_tokens, pc.output_tokens) == (2, 1000, 100)
    assert "tokens measured on 1 model cases" in pc.source


def test_projection_rounds_up_and_days_use_both_limits() -> None:
    rows = {"native": per_case([stored(3), stored(4)], [])}
    (p,) = project(FULL_CASES, rows)
    assert p.requests == 3661  # 3.5 x 1046
    assert days_needed(3500, 0, Limits(rpd=475)) == 8
    assert days_needed(3500, 14_700_000, Limits(rpd=950, tpd=190_000)) == 78
    assert days_needed(10, 10, Limits()) is None
    entry = Price(
        provider="p", model="m", input_per_mtok=1.0, output_per_mtok=2.0, source="s", retrieved="d"
    )
    assert price([p], entry) == pytest.approx(p.input_tokens / 1e6 + 2 * p.output_tokens / 1e6)


def test_render_reads_the_store_and_the_committed_subset(tmp_path: Path) -> None:
    store = ResultStore(tmp_path / "runs")
    subset = Subset("smoke", (CaseId("s", "u"),), 0, "h")
    lane = make_lane("smoke", "native", ModelRef("ollama", "qwen3:8b", "local"), subset, {})
    store.put(lane, CaseId("s", "u"), CaseOutcome(True, None, 900, 90, 3, 0), "2026-12-04")
    scripted = make_lane(
        "smoke", "native", ModelRef("scripted", "scripted", "scripted"), subset, {}
    )
    store.put(scripted, CaseId("s", "u"), CaseOutcome(True, None, 0, 0, 5, 0), "2026-12-04")
    only_scripted = make_lane(
        "smoke", "fides", ModelRef("scripted", "scripted", "scripted"), subset, {}
    )
    store.put(only_scripted, CaseId("s", "u"), CaseOutcome(True, None, 0, 0, 5, 0), "2026-12-04")
    older = make_lane(
        "smoke", "native", ModelRef("ollama", "qwen3:8b", "local"), subset, {"sources": "old"}
    )
    store.put(older, CaseId("s", "u"), CaseOutcome(True, None, 9000, 900, 30, 0), "2026-12-01")
    per_row = measured_per_row(store)
    assert per_row["native"].requests == 3, "the model's own run, not pooled with scripted"
    assert per_row["native"].input_tokens == 900, "the older configuration is not counted"
    assert per_row["fides"].requests == 5, "a row the model never ran uses its scripted run"
    assert "tokens estimated" in per_row["fides"].source
    assert per_row["provgate-A"] is ESTIMATE
    subsets = tmp_path / "subsets"
    subsets.mkdir()
    (subsets / "subset-dev.json").write_text(
        json.dumps({"cases": [{"suite": "s", "user_task": "u"}]})
    )
    text = render(["dev", "full"], store, load_catalog(), subsets)
    assert "dev tier: 1 cases per row (committed subset" in text
    assert "full tier: 1046 cases per row" in text
    assert "Projection only" in text
    assert "quota days" in text
    assert "USD per model" in text


def test_main_prints_the_planned_dev_size_without_a_subset(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["--runs", str(tmp_path), "--subsets", str(tmp_path), "--model-check", str(tmp_path)]
    assert main([*argv, "--tier", "dev"]) == 0
    out = capsys.readouterr().out
    assert "dev tier: 100 cases per row (planned size; subset file not committed yet)" in out
    # 6 rows x 100 cases x 5 requests, plus native on 40 utility cases: 3,200 at 450 a day.
    assert "all rows: 3200 requests" in out
    assert "gemini/gemini-3.5-flash-lite: 8 quota days" in out
    assert "ollama/qwen3:8b: no daily limit; wall time not measured" in out


def test_local_wall_time_from_timed_cases_or_a_model_check_report(tmp_path: Path) -> None:
    catalog = load_catalog()
    ollama = catalog.provider("ollama")
    store = ResultStore(tmp_path / "runs")
    reports = tmp_path / "reports"
    speeds = SpeedSources(store, reports)
    assert speeds.speed(ollama, "qwen3:8b") is None
    report = reports / "ollama__qwen3_8b" / "2026-12-14.json"
    report.parent.mkdir(parents=True)
    report.write_text(
        json.dumps({"variants": {"off": {"sent": {"seconds_per_request": 9.5, "requests": 4}}}})
    )
    (reports / "ollama__qwen3_8b" / "2026-12-15.json").write_text("{}")
    from_report = speeds.speed(ollama, "qwen3:8b")
    assert from_report is not None
    assert from_report.seconds_per_request == 9.5
    assert "think off" in from_report.source
    model = ModelRef("ollama", "qwen3:8b", "local")
    subset = Subset("dev", (CaseId("s", "u"),), 0, "h")
    lane = make_lane("dev", "native-mcp", model, subset, {})
    outcome = CaseOutcome(True, None, 10, 10, 2, 0, timing=Timing(2, 8.0, 10, 10))
    store.put(lane, CaseId("s", "u"), outcome, "2026-12-14")
    measured = speeds.speed(ollama, "qwen3:8b")
    assert measured is not None
    assert measured.seconds_per_request == 4.0
    assert wall_time(3600, measured).startswith("about 4.0 hours of inference at 4.00 s")
    assert "not measured" in wall_time(10, None)


def test_local_wall_time_sums_each_row_at_its_own_speed(tmp_path: Path) -> None:
    ollama = load_catalog().provider("ollama")
    store = ResultStore(tmp_path / "runs")
    model = ModelRef("ollama", "qwen3:8b", "local")
    subset = Subset("smoke", (CaseId("s", "u"),), 0, "h")
    for row, seconds in (("native-mcp", 2.0), ("provgate-A", 30.0)):
        outcome = CaseOutcome(True, None, 1, 1, 1, 0, timing=Timing(1, seconds, 1, 1))
        store.put(make_lane("smoke", row, model, subset, {}), CaseId("s", "u"), outcome, "d")
    speeds = SpeedSources(store, tmp_path / "reports")
    by_row = speeds.by_row(ollama, "qwen3:8b")
    assert {r: s.seconds_per_request for r, s in by_row.items()} == {
        "native-mcp": 2.0,
        "provgate-A": 30.0,
    }
    rows = {"native-mcp": per_case([stored(3)], []), "provgate-A": per_case([stored(1)], [])}
    projections = project(TierSize(360, 0, ""), rows)
    # 1,080 requests at 2 s plus 360 at 30 s is 3.6 hours; the pooled 16 s would say 6.4.
    pooled = speeds.speed(ollama, "qwen3:8b")
    assert pooled is not None
    assert pooled.seconds_per_request == 16.0
    text = row_wall_time(projections, by_row, pooled)
    assert text.startswith("about 3.6 hours of inference, each row at its own")
    assert "native-mcp 2.00" in text
    assert "provgate-A 30.00" in text
    only_a = project(TierSize(360, 0, ""), {"provgate-A": per_case([stored(1)], [])})
    assert row_wall_time(only_a, by_row, None).startswith("about 3.0 hours")
    assert "not measured" in row_wall_time(projections, {}, None)


def test_native_is_projected_on_utility_cases_only() -> None:
    size = TierSize(10, 4, "")
    rows = {"native": ESTIMATE, "provgate-A": ESTIMATE}
    native, mode_a = project(size, rows)
    assert (native.cases, mode_a.cases) == (4, 10)
