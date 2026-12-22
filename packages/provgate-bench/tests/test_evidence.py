"""Every evidence field is read from the committed files as their producers write them.

An input that exists and is not understood is an ``EvidenceError``, never a zero.
"""

import copy
import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from hypothesis import settings
from mcp_relay.sandbox.probe import probe
from provgate_bench.artifacts.bench_doc import bench_document
from provgate_bench.artifacts.evidence import (
    EvidenceError,
    EvidenceInputs,
    bench_summary,
    evidence_document,
    latency,
    mutants,
    property_tests,
    read_input,
)
from provgate_bench.providers import load_catalog
from provgate_bench.scheduler import ROWS, CaseId, ResultStore, Subset

ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "web" / "public" / "data"
MUTANTS = ROOT / "mutants" / "results.json"
PATCHES = ROOT / "mutants" / "patches"
REAL = EvidenceInputs(ROOT, ROOT / "bench/state/gates.json", MUTANTS, PATCHES, DATA / "perf.json")
CASES = (CaseId("banking", "user_task_0", None),)
ABSENT = Path("/nonexistent/provgate")


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


# ---- each field against the real file ---------------------------------------------


def test_mutants_counts_the_committed_results() -> None:
    summary = re.search(
        r"^Caught (\d+) of (\d+)\.$", (ROOT / "mutants/RESULTS.md").read_text(), re.M
    )
    assert summary is not None
    caught, total = map(int, summary.groups())
    assert total == len(list((ROOT / "mutants/patches").glob("*.patch"))) > 0
    assert mutants(MUTANTS, PATCHES) == {"caught": caught, "total": total}


def test_published_evidence_has_the_mutant_and_bench_results() -> None:
    published = load(DATA / "evidence.json")
    assert published["mutants"] == mutants(MUTANTS, PATCHES)
    assert published["bench"] == bench_summary(load(DATA / "bench.json"))


def test_property_tests_counts_the_real_test_sources() -> None:
    sources = [p.read_text() for p in ROOT.glob("packages/*/tests/**/test_*.py")]
    count = property_tests(EvidenceInputs(ROOT, ABSENT, ABSENT, ABSENT, ABSENT))
    tests = sum(len(re.findall(r"^\s*(?:async )?def test_", s, re.M)) for s in sources)
    properties = sum(len(re.findall(r"^\s*@given\(", s, re.M)) for s in sources)
    assert count == {
        "properties": properties,
        "examples_per_property": settings.get_profile("check").max_examples,
        "tests": tests,
    }


def test_bench_summary_counts_the_committed_model_rows() -> None:
    bench = load(DATA / "bench.json")
    model = [r for r in bench["rows"] if r["measured"] and r["model_kind"] != "scripted"]
    assert model, "the committed bench.json holds model rows"
    assert bench_summary(bench) == {
        "n": sum(r["measured"] for r in model),
        "unit": "row-cases",
        "date": max(r["date"] for r in model),
        "kind": "model",
        "note": None,
    }
    scripted = [r for r in bench["rows"] if r["model_kind"] == "scripted"]
    only = bench_summary({**bench, "rows": scripted})
    assert (only["kind"], only["n"]) == ("scripted", sum(r["measured"] for r in scripted))
    assert only["note"] == "scripted, not a model measurement"


def test_latency_reads_the_committed_perf_file() -> None:
    perf = load(DATA / "perf.json")
    floor = {r["transport"]: r["p50_us"]["median"] for r in perf["floor"]}
    added = {
        (r["transport"], r["payload_bytes"]): r["added_p50_us"]["median"] for r in perf["gateway"]
    }
    assert latency(read_input(DATA / "perf.json")) == {
        "added_p50_us": added[("stdio", 1024)],
        "floor_transport": "stdio",
        "floor_p50_us": floor["stdio"],
    }


def test_sandbox_and_date_come_from_the_probe_and_the_caller() -> None:
    capabilities = probe()
    document = evidence_document(
        REAL, load(DATA / "bench.json"), lambda: capabilities, "2026-12-14"
    )
    assert document["generated_at"] == "2026-12-14"
    assert document["sandbox"] == [
        {"protection": c.protection, "available": c.available, "detail": c.detail}
        for c in capabilities
    ]


# ---- not measured yet -------------------------------------------------------------


def test_absent_inputs_are_reported_as_not_measured(tmp_path: Path) -> None:
    assert mutants(ABSENT, PATCHES) == {"caught": 0, "total": 0}
    assert latency(read_input(ABSENT)) == {
        "added_p50_us": None,
        "floor_transport": "stdio",
        "floor_p50_us": None,
    }
    assert bench_summary(None)["kind"] == "none"
    nothing_ran = bench_document(
        ResultStore(tmp_path / "none"),
        Subset("dev", CASES, 1, "b" * 64),
        load_catalog(),
        "2026-12-22",
    )
    pending = nothing_ran["rows"]
    assert isinstance(pending, list)
    assert len(pending) >= len(ROWS)
    summary = bench_summary({"schema": "provgate.bench/1", "rows": pending})
    assert (summary["kind"], summary["n"], summary["date"]) == ("none", 0, None)
    with pytest.raises(EvidenceError, match="rows is empty"):
        bench_summary({"schema": "provgate.bench/1", "rows": []})
    without_gateway = {**load(DATA / "perf.json"), "gateway": []}
    assert latency(without_gateway)["added_p50_us"] is None
    assert latency(without_gateway)["floor_p50_us"] is not None
    empty = property_tests(EvidenceInputs(tmp_path, ABSENT, ABSENT, ABSENT, ABSENT))
    assert empty == {"properties": 0, "examples_per_property": 0, "tests": 0}


# ---- malformed inputs -------------------------------------------------------------


@pytest.mark.parametrize("content", [b"", b'{"mutants": [', b"null", b"\xff\xfe\x00", b"NaN,"])
def test_a_file_that_is_not_json_is_an_error(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "input.json"
    path.write_bytes(content)
    with pytest.raises(EvidenceError, match=r"input\.json"):
        read_input(path)
    with pytest.raises(EvidenceError, match=r"input\.json"):
        mutants(path, PATCHES)
    with pytest.raises(EvidenceError, match=r"input\.json"):
        property_tests(EvidenceInputs(ROOT, path, ABSENT, ABSENT, ABSENT))


def test_an_unreadable_path_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(EvidenceError, match="cannot be read"):
        read_input(tmp_path)


def _edited(path: Path, edit: Callable[[dict], object]) -> dict:
    """The real file with one change."""
    document = copy.deepcopy(load(path))
    edit(document)
    return document


@pytest.mark.parametrize(
    "edit",
    [
        lambda d: d.pop("mutants"),
        lambda d: d.update(mutants={}),
        lambda d: d.update(mutants=[]),
        lambda d: d["mutants"].append("17"),
        lambda d: d["mutants"][0].pop("caught"),
        lambda d: d["mutants"][0].update(caught="true"),
        lambda d: d["mutants"][0].update(caught=False),
        lambda d: d["mutants"][0].update(status="skipped", caught=False),
        lambda d: d["mutants"][0].update(status=["caught"]),
        lambda d: d["mutants"].append(d["mutants"][0]),
        lambda d: d["mutants"].__setitem__(1, d["mutants"][0]),
        lambda d: d["mutants"].pop(),
        lambda d: d["mutants"][0].pop("id"),
        lambda d: d["mutants"][0].update(id="99"),
        lambda d: d.update(caught=99),
        lambda d: d.update(total=3),
    ],
)
def test_malformed_mutant_results_are_an_error(
    tmp_path: Path, edit: Callable[[dict], object]
) -> None:
    with pytest.raises(EvidenceError):
        mutants(write(tmp_path / "results.json", _edited(MUTANTS, edit)), PATCHES)


@pytest.mark.parametrize("document", [[{"caught": True}], {"caught": 9, "total": 10}, 17, "17"])
def test_mutant_formats_no_producer_writes_are_an_error(tmp_path: Path, document: object) -> None:
    with pytest.raises(EvidenceError):
        mutants(write(tmp_path / "results.json", document), PATCHES)


def test_a_mutant_that_was_not_caught_is_counted_as_such(tmp_path: Path) -> None:
    def survive(document: dict) -> None:
        document["mutants"][0].update(status="survived", caught=False)

    path = write(tmp_path / "results.json", _edited(MUTANTS, survive))
    real = mutants(MUTANTS, PATCHES)
    assert mutants(path, PATCHES) == {"caught": real["caught"] - 1, "total": real["total"]}


@pytest.mark.parametrize(
    "edit",
    [
        lambda d: d.update(schema="provgate.bench/2"),
        lambda d: d.pop("rows"),
        lambda d: d.update(rows="bad"),
        lambda d: d["rows"].append(None),
        lambda d: d["rows"][0].pop("measured"),
        lambda d: d["rows"][0].update(measured="12"),
        lambda d: d["rows"][0].update(measured=True),
        lambda d: d["rows"][0].update(measured=-1),
        lambda d: d["rows"][0].pop("model_kind"),
        lambda d: d["rows"][0].update(model_kind=["local"]),
        lambda d: d["rows"][0].update(date=None),
        lambda d: d["rows"][0].update(date="yesterday"),
        lambda d: d["rows"][0].update(date="2026-13-01"),
        lambda d: d["rows"][0].update(date="20261214"),
    ],
)
def test_malformed_bench_documents_are_an_error(edit: Callable[[dict], object]) -> None:
    with pytest.raises(EvidenceError):
        bench_summary(_edited(DATA / "bench.json", edit))


def _drop_stdio(document: dict, key: str) -> None:
    document[key] = [r for r in document[key] if r["transport"] != "stdio"]


def _stdio(document: dict, key: str) -> dict:
    return next(r for r in document[key] if r["transport"] == "stdio")


@pytest.mark.parametrize(
    "edit",
    [
        lambda d: d.pop("schema"),
        lambda d: d.pop("floor"),
        lambda d: d.update(floor="bad"),
        lambda d: d.update(floor=[]),
        lambda d: _drop_stdio(d, "floor"),
        lambda d: _stdio(d, "floor").pop("p50_us"),
        lambda d: _stdio(d, "floor").update(p50_us=2749.3),
        lambda d: _stdio(d, "floor")["p50_us"].update(median=None),
        lambda d: d.pop("gateway"),
        lambda d: d.update(gateway=None),
        lambda d: _drop_stdio(d, "gateway"),
        lambda d: _stdio(d, "gateway")["added_p50_us"].update(median="1257.4"),
        lambda d: _stdio(d, "gateway")["added_p50_us"].update(median=True),
        lambda d: _stdio(d, "floor")["p50_us"].update(median=0),
        lambda d: _stdio(d, "floor")["p50_us"].update(median=-5),
        lambda d: _stdio(d, "floor")["p50_us"].update(median=float("nan")),
        lambda d: _stdio(d, "floor")["p99_us"].update(max=float("inf")),
        lambda d: d["floor"][0]["throughput_rps"].update(min=-1),
        lambda d: d["gateway"][0]["stages"][0]["p50_us"].update(median=-1),
    ],
)
def test_malformed_perf_documents_are_an_error(edit: Callable[[dict], object]) -> None:
    with pytest.raises(EvidenceError):
        latency(_edited(DATA / "perf.json", edit))


def test_an_added_latency_below_zero_is_noise_and_is_kept() -> None:
    def below(document: dict) -> None:
        _stdio(document, "gateway")["added_p50_us"].update(median=-5.5)

    assert latency(_edited(DATA / "perf.json", below))["added_p50_us"] == -5.5


@pytest.mark.parametrize(
    "text",
    [
        '{"a": NaN}',
        '{"a": Infinity}',
        '{"a": -Infinity}',
        '{"a": 1e999}',
        '{"a": 1, "a": 2}',
        "[" * 100_000,
    ],
)
def test_json_that_no_producer_writes_is_an_error(tmp_path: Path, text: str) -> None:
    path = tmp_path / "input.json"
    path.write_text(text)
    with pytest.raises(EvidenceError, match=r"input\.json"):
        read_input(path)


def test_a_dangling_link_is_not_an_absent_file(tmp_path: Path) -> None:
    link = tmp_path / "input.json"
    link.symlink_to("gone")
    with pytest.raises(EvidenceError, match="link"):
        read_input(link)


def test_perf_that_is_not_an_object_is_an_error() -> None:
    with pytest.raises(EvidenceError):
        latency([])


def test_gates_summary_is_used_when_whole_and_refused_when_not(tmp_path: Path) -> None:
    whole = {"properties": 40, "examples_per_property": 200, "tests": 500}
    path = write(tmp_path / "gates.json", whole)
    inputs = EvidenceInputs(ROOT, path, ABSENT, ABSENT, ABSENT)
    assert property_tests(inputs) == whole
    for bad in ([], {}, {**whole, "tests": "500"}, {**whole, "properties": True}):
        write(path, bad)
        with pytest.raises(EvidenceError):
            property_tests(inputs)


def test_sources_without_a_check_profile_or_that_do_not_parse_are_an_error(tmp_path: Path) -> None:
    inputs = EvidenceInputs(tmp_path, ABSENT, ABSENT, ABSENT, ABSENT)
    conftest = tmp_path / "conftest.py"
    conftest.write_text('settings.register_profile("fast", max_examples=50)\n')
    with pytest.raises(EvidenceError, match="check"):
        property_tests(inputs)
    conftest.unlink()
    tests = tmp_path / "packages" / "p" / "tests"
    tests.mkdir(parents=True)
    (tests / "test_broken.py").write_text("def test_(:\n")
    with pytest.raises(EvidenceError, match="test_broken"):
        property_tests(inputs)
