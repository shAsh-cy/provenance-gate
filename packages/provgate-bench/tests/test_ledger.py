"""The spend ledger persists per quota day and writes atomically."""

import json
from pathlib import Path

import pytest
from provgate.clock import ManualClock
from provgate_agent.ports import Usage
from provgate_bench.ledger import Ledger, LedgerError, atomic_write_text, stable_json
from provgate_bench.providers import Catalog, Limits, Provider

# 2027-01-15 07:00 UTC is 23:00 on 2027-01-14 in Los Angeles.
START = 1_800_000_000.0 - (1_800_000_000 % 86_400) + 7 * 3600


def catalog(limits: Limits | None = None, margin: float = 1.0) -> Catalog:
    provider = Provider(
        name="cloud",
        kind="cloud",
        base_url="https://cloud.invalid/v1",
        key_env="CLOUD_KEY",
        reset="America/Los_Angeles",
        models=("m",),
        use="dev",
    )
    return Catalog((provider,), {"cloud": {"m": limits or Limits()}}, margin, ())


def test_spend_survives_a_reload_and_is_kept_per_quota_day(tmp_path: Path) -> None:
    clock = ManualClock(START)
    path = tmp_path / "state" / "ledger.json"
    ledger = Ledger(path, catalog(), clock)
    assert ledger.day("cloud") == "2027-01-14"
    ledger.add("cloud", "m", Usage(100, 7))
    ledger.add("cloud", "m", Usage(50, 3))
    again = Ledger(path, catalog(), clock)
    assert again.today("cloud", "m").requests == 2
    assert again.today("cloud", "m").tokens == 160
    clock.advance(3600 + 60)  # past midnight in Los Angeles
    assert again.today("cloud", "m").requests == 0
    data = json.loads(path.read_text())
    assert data["schema"] == "provgate.ledger/1"
    assert list(data["spend"]["cloud"]["m"]) == ["2027-01-14"]


def test_minute_window_forgets_old_requests(tmp_path: Path) -> None:
    clock = ManualClock(START)
    ledger = Ledger(tmp_path / "l.json", catalog(), clock)
    ledger.add("cloud", "m", Usage(10, 0))
    clock.advance(30)
    ledger.add("cloud", "m", Usage(5, 5))
    window = ledger.window("cloud", "m")
    assert (window.requests, window.tokens, window.oldest) == (2, 20, START)
    clock.advance(31)
    assert ledger.window("cloud", "m").requests == 1
    clock.advance(60)
    assert ledger.window("cloud", "m").oldest is None


def test_exhausted_mark_lasts_for_the_quota_day(tmp_path: Path) -> None:
    clock = ManualClock(START)
    ledger = Ledger(tmp_path / "l.json", catalog(), clock)
    ledger.mark_exhausted("cloud", "m")
    assert Ledger(tmp_path / "l.json", catalog(), clock).is_exhausted("cloud", "m")
    assert ledger.spent() == [("cloud", "m")]
    clock.advance(2 * 3600)
    assert not ledger.is_exhausted("cloud", "m")


def test_a_corrupt_ledger_is_never_replaced_silently(tmp_path: Path) -> None:
    path = tmp_path / "l.json"
    path.write_text("{not json")
    with pytest.raises(LedgerError):
        Ledger(path, catalog(), ManualClock(START))
    assert path.read_text() == "{not json"


def test_atomic_write_leaves_no_temporary_file_on_failure(tmp_path: Path) -> None:
    target = tmp_path / "out.json"
    atomic_write_text(target, stable_json({"b": 1, "a": [1, 2]}))
    assert target.read_text() == '{\n  "a": [\n    1,\n    2\n  ],\n  "b": 1\n}\n'
    with pytest.raises(ValueError, match="Out of range"):
        atomic_write_text(target, stable_json({"x": float("nan")}))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out.json"]


def test_atomic_write_cleans_up_when_the_write_fails(tmp_path: Path) -> None:
    target = tmp_path / "out.txt"
    with pytest.raises(UnicodeEncodeError):
        atomic_write_text(target, "\udcff")
    assert list(tmp_path.iterdir()) == []
