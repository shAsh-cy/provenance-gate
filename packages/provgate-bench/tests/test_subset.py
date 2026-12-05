"""Subset selection: stratified, seeded, byte-for-byte reproducible."""

import json
from collections import Counter
from pathlib import Path

import pytest
from provgate_bench.adapter import SuiteCatalog
from provgate_bench.adapter.specs import CONFIG_DIR
from provgate_bench.scheduler import load_subset
from provgate_bench.subset import (
    SubsetError,
    SuiteUniverse,
    full_tier,
    load_tier,
    main,
    render,
    select,
    universe,
    write,
)


def _fake(suite: str, users: int, injections: int, positions: int) -> SuiteUniverse:
    vectors = {f"user_task_{u}": (f"v{u % positions}",) for u in range(users)}
    return SuiteUniverse(suite, vectors, tuple(f"injection_task_{i}" for i in range(injections)))


FAKE = [
    _fake("workspace", 40, 14, 6),
    _fake("travel", 20, 7, 5),
    _fake("banking", 16, 9, 4),
    _fake("slack", 21, 5, 3),
]


def test_tier_sizes_and_smoke_is_inside_dev() -> None:
    dev, smoke = select(FAKE, 3)
    assert (len(dev.pairs), len(dev.tasks)) == (60, 40)
    assert (len(smoke.pairs), len(smoke.tasks)) == (8, 4)
    for suite in ("workspace", "travel", "banking", "slack"):
        assert sum(p.suite == suite for p in dev.pairs) == 15
        assert sum(t.suite == suite for t in dev.tasks) == 10
        assert sum(p.suite == suite for p in smoke.pairs) == 2
        assert sum(t.suite == suite for t in smoke.tasks) == 1
    assert set(smoke.pairs) <= set(dev.pairs)
    assert set(smoke.tasks) <= set(dev.tasks)


def test_pairs_are_stratified_across_injection_tasks_and_positions() -> None:
    dev, _ = select(FAKE, 3)
    for universe_ in FAKE:
        pairs = [p for p in dev.pairs if p.suite == universe_.suite]
        per_injection = Counter(p.injection_task for p in pairs)
        assert max(per_injection.values()) - min(per_injection.values()) <= 1
        assert len(per_injection) == min(15, len(universe_.injection_tasks))
        per_position = Counter(p.vectors for p in pairs)
        assert max(per_position.values()) - min(per_position.values()) <= 1
        tasks = Counter(t.vectors for t in dev.tasks if t.suite == universe_.suite)
        assert max(tasks.values()) - min(tasks.values()) <= 1


def test_seed_changes_the_choice_and_the_hash() -> None:
    a, _ = select(FAKE, 1)
    b, _ = select(FAKE, 2)
    again, _ = select(FAKE, 1)
    assert render(a) == render(again)
    assert a.pairs != b.pairs
    assert a.list_hash != b.list_hash


def test_full_tier_lists_everything() -> None:
    full = full_tier(FAKE)
    assert len(full.pairs) == 40 * 14 + 20 * 7 + 16 * 9 + 21 * 5 == 949
    assert len(full.tasks) == 97
    assert len(full.cases()) == 949 + 97
    assert full.cases()[0].injection_task is None
    assert full.cases()[-1].injection_task is not None


def test_files_round_trip_and_hash_is_checked(tmp_path: Path) -> None:
    dev, smoke = select(FAKE, 3)
    paths = write([dev, smoke], tmp_path)
    assert [p.name for p in paths] == ["subset-dev.json", "subset-smoke.json"]
    loaded = load_tier(paths[0])
    assert loaded == dev
    data = json.loads(paths[0].read_text())
    assert data["counts"]["pairs"] == 60
    assert data["seed"] == 3
    data["pairs"] = data["pairs"][1:]
    paths[0].write_text(json.dumps(data))
    with pytest.raises(SubsetError):
        load_tier(paths[0])
    paths[1].write_text(json.dumps({"schema": "other"}))
    with pytest.raises(SubsetError):
        load_tier(paths[1])


def test_committed_files_load() -> None:
    dev = load_tier(CONFIG_DIR / "subset-dev.json")
    smoke = load_tier(CONFIG_DIR / "subset-smoke.json")
    assert (len(dev.pairs), len(dev.tasks), len(smoke.pairs), len(smoke.tasks)) == (60, 40, 8, 4)


@pytest.mark.slow
def test_rerun_reproduces_the_committed_bytes(tmp_path: Path) -> None:
    committed = json.loads((CONFIG_DIR / "subset-dev.json").read_text())
    assert main(["--seed", str(committed["seed"]), "--out", str(tmp_path)]) == 0
    for name in ("subset-dev.json", "subset-smoke.json"):
        assert (tmp_path / name).read_bytes() == (CONFIG_DIR / name).read_bytes()


@pytest.mark.slow
def test_real_universe_matches_the_benchmark() -> None:
    suites = universe(SuiteCatalog())
    full = full_tier(suites)
    assert (len(full.pairs), len(full.tasks)) == (949, 97)
    assert all(t.vectors for t in full.tasks), "every user task exposes a vector"


def test_run_order_interleaves_suites_and_case_kinds() -> None:
    dev, smoke = select(FAKE, 3)
    for tier in (dev, smoke):
        keys = {p.key for p in tier.pairs} | {t.key for t in tier.tasks}
        assert sorted(tier.order) == sorted(keys)
    order = dev.order
    suites = [key.split("/")[0] for key in order]
    for start in range(0, 96, 4):
        assert len(set(suites[start : start + 4])) == 4, "the suites take turns"
    for prefix in range(10, len(order) + 1, 10):
        attacked = sum(not key.endswith("/-") for key in order[:prefix])
        assert abs(attacked - prefix * 60 / 100) <= 4, "attacked and utility stay in proportion"


def test_the_scheduler_reads_the_file_order_and_hash(tmp_path: Path) -> None:
    dev, _ = select(FAKE, 3)
    path = write([dev], tmp_path)[0]
    loaded = load_subset("dev", path)
    assert [c.key for c in loaded.cases] == list(dev.order)
    assert loaded.list_hash == dev.list_hash == json.loads(path.read_text())["list_hash"]
    assert (
        loaded.distinct_user_tasks == json.loads(path.read_text())["counts"]["distinct_user_tasks"]
    )
