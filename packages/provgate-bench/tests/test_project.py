"""The projection uses measured smoke numbers when they exist and labels estimates."""

import json
from pathlib import Path

import pytest
from provgate_bench.project import (
    ESTIMATE,
    FULL_CASES,
    days_needed,
    main,
    measured_per_row,
    per_case,
    price,
    project,
    render,
)
from provgate_bench.providers import Limits, Price, load_catalog
from provgate_bench.scheduler import (
    CaseId,
    CaseOutcome,
    ModelRef,
    ResultStore,
    StoredCase,
    Subset,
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
    per_row = measured_per_row(store)
    assert per_row["native"].requests == 4
    assert per_row["native"].input_tokens == 4 * 300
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
    assert main(["--runs", str(tmp_path), "--subsets", str(tmp_path), "--tier", "dev"]) == 0
    out = capsys.readouterr().out
    assert "dev tier: 100 cases per row (planned size; subset file not committed yet)" in out
    assert "gemini/gemini-3.5-flash-lite: 8 quota days" in out
