"""FileStore: atomic writes, mode 600, key validation."""

from __future__ import annotations

import errno
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from provgate import storage
from provgate.cli.failures import explain
from provgate.storage import (
    FileStore,
    InvalidKeyError,
    MemoryStore,
    NoExclusiveCreateError,
    OwnerLocks,
    file_lock,
    write_atomic,
    write_new,
)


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


def test_create_keeps_what_is_there(tmp_path: Path) -> None:
    for store in (FileStore(tmp_path), MemoryStore()):
        assert store.create("a/b", b"1")
        assert not store.create("a/b", b"1")
        assert not store.create("a/b", b"2")
        assert store.get("a/b") == b"1"
        assert store.keys("") == ["a/b"]
    assert [p.name for p in (tmp_path / "a").iterdir()] == ["b"]


@pytest.fixture(params=["EPERM", "EACCES", "EINVAL", "EOPNOTSUPP"])
def no_hard_links(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    def link(_: Path, __: Path) -> None:
        raise OSError(getattr(errno, request.param), "no links here")

    monkeypatch.setattr(storage.os, "link", link)


@pytest.mark.usefixtures("no_hard_links")
def test_without_hard_links_a_file_is_still_created_whole_and_once(tmp_path: Path) -> None:
    path = tmp_path / "server.key"
    with ThreadPoolExecutor(8) as pool:
        for _ in range(50):
            datas = [bytes([n]) * 32 for n in range(8)]
            tries = [pool.submit(_created, path, data) for data in datas]
            won = [data for data, tried in zip(datas, tries, strict=True) if tried.result()]
            assert won == [path.read_bytes()]
            assert [p.name for p in tmp_path.iterdir()] == ["server.key"]
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            path.unlink()


def _created(path: Path, data: bytes) -> bool:
    try:
        write_new(path, data)
    except FileExistsError:
        return False
    return True


@pytest.mark.usefixtures("no_hard_links")
def test_without_links_and_locks_the_cause_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def flock(_: int, __: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(storage.fcntl, "flock", flock)
    with pytest.raises(NoExclusiveCreateError, match="neither hard links nor file locks"):
        write_new(tmp_path / "server.key", b"k")
    assert list(tmp_path.iterdir()) == []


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


def test_a_write_is_on_disk_before_it_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The content is synced before the rename makes it visible, and the directory, which
    holds the name, after it."""
    store = FileStore(tmp_path)
    done: list[str] = []
    fsync, rename = os.fsync, os.replace

    def synced(fd: int) -> None:
        done.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        fsync(fd)

    def replaced(source: Path, target: Path) -> None:
        done.append("rename")
        rename(source, target)

    monkeypatch.setattr(os, "fsync", synced)
    monkeypatch.setattr(os, "replace", replaced)
    store.put("a", b"1")
    assert done == ["file", "rename", "directory"]


def test_a_key_does_not_end_with_a_newline(tmp_path: Path) -> None:
    with pytest.raises(InvalidKeyError):
        FileStore(tmp_path).put("a\n", b"1")


def test_an_owner_keeps_others_out_until_it_drops_the_name(tmp_path: Path) -> None:
    one, two = OwnerLocks(tmp_path), OwnerLocks(tmp_path)
    assert one.take("a")
    assert one.take("a")
    assert not one.held("a")
    assert two.held("a")
    assert not two.take("a")
    two.drop("a")  # not its own
    assert two.held("a")
    one.drop("a")
    assert not two.held("a")
    assert list(tmp_path.iterdir()) == []
    assert two.take("a")
    two.drop("a")


def test_lock_files_are_closed_to_others_whatever_the_umask(tmp_path: Path) -> None:
    before = os.umask(0)
    try:
        with file_lock(tmp_path / "state" / "x.lock"):
            assert OwnerLocks(tmp_path / "state" / "sessions").take("s")
    finally:
        os.umask(before)
    made = [tmp_path / "state", *(tmp_path / "state").rglob("*")]
    assert len(made) == 4
    assert not [path for path in made if path.stat().st_mode & 0o077]


def test_a_file_system_without_locks_is_named_to_the_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unsupported(_fd: int, _operation: int) -> None:
        raise OSError(errno.ENOLCK, os.strerror(errno.ENOLCK))

    monkeypatch.setattr(storage.fcntl, "flock", unsupported)
    path = tmp_path / "x.lock"
    with pytest.raises(OSError, match="no file lock is possible here") as caught, file_lock(path):
        raise AssertionError("the block ran without a lock")
    shown = explain(caught.value, lambda *words: " ".join(words)).problem
    assert str(path) in shown
    assert "set state_dir to a path on a Linux file system" in shown
    with pytest.raises(OSError, match="no file lock is possible here"):
        OwnerLocks(tmp_path).take("a")
