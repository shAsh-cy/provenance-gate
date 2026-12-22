"""Unit tests for scripts/gate.py: stage selection, stamp paths, dirty detection."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "gate", Path(__file__).resolve().parent.parent / "gate.py"
)
assert _SPEC is not None
assert _SPEC.loader is not None
gate = importlib.util.module_from_spec(_SPEC)
sys.modules["gate"] = gate
_SPEC.loader.exec_module(gate)

SHA = "0123456789abcdef0123456789abcdef01234567"
A, B, C = gate.Stage("a", ("a",)), gate.Stage("b", ("b1", "b2")), gate.Stage("c", ("c",))


def test_every_named_stage_of_make_full_is_listed_once_in_order():
    names = [s.name for s in gate.STAGES]
    assert names == [
        "check",
        "test-full",
        "e2e",
        "audit-crash",
        "mutants",
        "perf",
        "lighthouse",
        "replay",
        "oracle",
        "soak-short",
        "guide",
        "audits",
    ]
    assert all(s.targets for s in gate.STAGES)


def test_stamp_path_is_keyed_by_the_full_sha_and_stage(tmp_path):
    assert gate.stamp_path(tmp_path, SHA, "test-full") == tmp_path / ".gate" / SHA / "test-full.ok"


def test_a_clean_tree_is_not_dirty():
    assert not gate.is_dirty("")


@pytest.mark.parametrize(
    "line",
    [" M packages/provgate/src/provgate/labels.py", "?? scripts/new.py", "A  Makefile"],
)
def test_a_change_outside_gate_and_outputs_is_dirty(line):
    assert gate.is_dirty(line + "\n")


def test_gate_dir_and_stage_outputs_do_not_make_the_tree_dirty():
    porcelain = "?? .gate/abc/check.ok\n M mutants/results.json\n M web/public/data/perf.json\n"
    assert not gate.is_dirty(porcelain)


def test_both_sides_of_a_rename_are_checked():
    assert gate.is_dirty("R  mutants/results.json -> src/x.py\n")
    assert gate.changed_paths('R  "a b" -> c\n') == ["a b", "c"]


def test_a_clean_tree_runs_only_stages_without_a_stamp():
    assert gate.to_run([A, B, C], {"a", "c"}, dirty=False) == [B]


def test_a_dirty_tree_runs_every_stage_even_when_stamped():
    assert gate.to_run([A, B, C], {"a", "b", "c"}, dirty=True) == [A, B, C]


def test_by_name_keeps_run_order_and_rejects_unknown_names():
    assert gate.by_name([A, B, C], ["c", "a"]) == [A, C]
    with pytest.raises(SystemExit):
        gate.by_name([A, B, C], ["oracle"])


def test_command_runs_every_target_of_the_stage():
    assert gate.command_of("make", B) == ["make", "--no-print-directory", "b1", "b2"]


def test_stamp_records_command_duration_and_versions():
    text = gate.stamp_text(B, SHA, ["make", "b1"], 12.34, {"python": "3.13.0"})
    data = json.loads(text)
    assert data["commit"] == SHA
    assert data["stage"] == "b"
    assert data["command"] == "make b1"
    assert data["seconds"] == 12.3
    assert data["versions"] == {"python": "3.13.0"}


def test_status_is_complete_only_when_every_stage_has_a_stamp():
    lines, complete = gate.status_report([A, B], SHA, {"a": {"seconds": 1}}, dirty=False)
    assert not complete
    assert lines[-1] == "incomplete: 1 of 2 stages missing (b)"
    lines, complete = gate.status_report(
        [A, B], SHA, {"a": {"seconds": 1}, "b": {"seconds": 2}}, dirty=False
    )
    assert complete
    assert lines[-1].startswith("complete")


def test_a_stage_left_out_is_never_shown_as_passed():
    lines, complete = gate.status_report([A, B], SHA, {"a": {"seconds": 1}}, False, ["b"])
    assert not complete
    assert lines[2].split(maxsplit=1) == ["b", "not run here"]
    assert lines[-1].startswith("incomplete")


@pytest.mark.parametrize(("not_here", "code"), [(["perf"], 0), ([], 1)])
def test_only_a_stage_left_out_on_purpose_may_be_missing(tmp_path, monkeypatch, not_here, code):
    """All stages but perf have a stamp; ``make`` is a command that fails."""
    monkeypatch.setattr(gate, "ROOT", tmp_path)
    monkeypatch.setattr(gate, "head", lambda: SHA)
    monkeypatch.setattr(gate, "porcelain", lambda: "")
    for stage in gate.STAGES:
        if stage.name != "perf":
            path = gate.stamp_path(tmp_path, SHA, stage.name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"commit": SHA, "seconds": 1}))
    assert gate.run("false", [], not_here) == code
    assert not gate.stamp_path(tmp_path, SHA, "perf").exists()


def test_a_stage_that_is_asked_for_cannot_be_left_out(monkeypatch):
    monkeypatch.setattr(gate, "head", lambda: SHA)
    monkeypatch.setattr(gate, "porcelain", lambda: "")
    with pytest.raises(SystemExit, match="perf is both asked for and left out"):
        gate.main(["run", "--make", "false", "--only", "perf", "--not-here", "perf"])


def test_status_notes_a_dirty_tree():
    lines, _ = gate.status_report([A], SHA, {"a": {"seconds": 1}}, dirty=True)
    assert "working tree has changes" in lines[-1]


def test_read_stamps_ignores_a_stamp_for_another_commit(tmp_path):
    good = gate.stamp_path(tmp_path, SHA, "a")
    good.parent.mkdir(parents=True)
    good.write_text(gate.stamp_text(A, SHA, ["make", "a"], 1.0, {}), encoding="utf-8")
    gate.stamp_path(tmp_path, SHA, "b").write_text(
        gate.stamp_text(B, "f" * 40, ["make", "b"], 1.0, {}), encoding="utf-8"
    )
    gate.stamp_path(tmp_path, SHA, "c").write_text("not json", encoding="utf-8")
    assert set(gate.read_stamps(tmp_path, SHA, [A, B, C])) == {"a"}


@pytest.mark.parametrize(
    ("flags", "dry"),
    [
        ("", False),
        ("n", True),
        ("in --no-print-directory", True),
        ("-j4 -- X=n", False),
        ("--no-print-directory", False),
        ("w -- STAGE=x", False),
        ("-n", True),
    ],
)
def test_a_make_dry_run_is_recognised_from_makeflags(flags, dry):
    assert gate.is_dry_run(flags) is dry


def test_the_short_soak_writes_no_tracked_file():
    """A stage that rewrites a tracked file outside OUTPUTS leaves the tree dirty, and
    no later stage of the same run is stamped. The 60 s soak inside make full once
    overwrote the published 30-minute result, bench/soak/result.json."""
    makefile = (Path(__file__).resolve().parents[2] / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("\nsoak-short:", 1)[1].split("\n\n", 1)[0]
    assert "--out bench/runs/" in recipe
    assert "bench/soak/result.json" not in recipe
