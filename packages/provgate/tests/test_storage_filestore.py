"""FileStore: atomic writes, mode 600, key validation."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from provgate.storage import FileStore, InvalidKeyError, MemoryStore, write_atomic


def test_file_store_matches_memory_store(tmp_path: Path) -> None:
    files, memory = FileStore(tmp_path), MemoryStore()
    ops = [("put", "a/b", b"1"), ("put", "a/c.json", b"2"), ("put", "a/b", b"3"),
           ("delete", "a/c.json", b""), ("put", "d_e", b"4"), ("delete", "zz", b"")]  # fmt: skip
    for op, key, value in ops:
        for store in (files, memory):
            if op == "put":
                store.put(key, value)
            else:
                store.delete(key)
    for prefix in ("", "a", "a/", "d"):
        assert files.keys(prefix) == memory.keys(prefix)
    for key in memory.keys(""):
        assert files.get(key) == memory.get(key)


def test_put_get_delete_and_modes(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "state")
    store.put("pins/srv/approved.json", b"1")
    store.put("pins/srv/approved.json", b"2")
    store.put("tokens", b"t")
    assert store.get("pins/srv/approved.json") == b"2"
    assert store.keys("pins/") == ["pins/srv/approved.json"]
    assert store.keys("") == ["pins/srv/approved.json", "tokens"]
    path = tmp_path / "state" / "pins" / "srv" / "approved.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    store.delete("tokens")
    store.delete("tokens")
    assert store.get("tokens") is None
    assert not [p for p in path.parent.iterdir() if p.name.startswith(".tmp-")]


def test_every_directory_is_closed_whatever_the_umask(tmp_path: Path) -> None:
    before = os.umask(0)
    try:
        FileStore(tmp_path / "state").put("pins/srv/approved.json", b"1")
    finally:
        os.umask(before)
    made = [p for p in (tmp_path / "state").rglob("*") if p.is_dir()]
    assert len(made) == 2
    assert {stat.S_IMODE(p.stat().st_mode) for p in made} == {0o700}


@pytest.mark.parametrize("key", ["", "/abs", "../up", "a/../b", "a//b", "sp ace", ".hidden"])
def test_invalid_keys(tmp_path: Path, key: str) -> None:
    with pytest.raises(InvalidKeyError):
        FileStore(tmp_path).put(key, b"x")


def test_failed_write_leaves_old_value_and_no_temp(tmp_path: Path) -> None:
    target = tmp_path / "v"
    write_atomic(target, b"old")

    with pytest.raises(TypeError):
        write_atomic(target, "not bytes")  # type: ignore[arg-type]
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["v"]


def test_memory_store() -> None:
    store = MemoryStore()
    store.put("a/b", b"1")
    assert store.keys("a") == ["a/b"]
    store.delete("a/b")
    store.delete("a/b")
    assert store.get("a/b") is None
