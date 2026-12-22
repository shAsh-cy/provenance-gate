"""Changes that somebody without the key makes to the log while gateways run (ADR 0082)."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

import pytest
from provgate import storage
from provgate.audit.anchor import (
    HEAD_FILE,
    AnchorError,
    Head,
    Intent,
    anchor_key,
    read_anchor,
    read_intent,
    read_signed,
    write_intent,
)
from provgate.audit.record import GENESIS, AuditKind, AuditRecord, seal
from provgate.audit.writer import (
    LOCK_FILE,
    AuditLog,
    list_segments,
    read_records,
    segment_name,
    verify_dir,
)
from provgate.clock import ManualClock
from provgate.config import AuditConfig

KEY = anchor_key(b"s" * 32)
MINE, OTHERS = 12, 32


class Disk:
    """The files of the log, as an attacker who can write them sees them."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.head = directory / HEAD_FILE
        self.old_head = b""

    @property
    def last(self) -> Path:
        return list_segments(self.directory)[-1]

    def lines(self, index: int = -1) -> list[bytes]:
        return list_segments(self.directory)[index].read_bytes().splitlines(keepends=True)

    def put(self, lines: list[bytes], *, renamed: bool = False) -> None:
        path = self.last
        if renamed:
            path.unlink()
            path = path.with_name(segment_name(int(path.name[6:14]) + 1))
        path.write_bytes(b"".join(lines))

    def cut(self, *, renamed: bool = False) -> None:
        self.put(self.lines()[:-2], renamed=renamed)

    def forge(self, *, renamed: bool) -> None:
        """Every record sealed again, one of them with another content."""
        out, prev = [], ""
        for record in read_records(self.directory):
            prev = prev or record.prev_hash
            body = {"forged": True} if len(out) == 5 else record.body
            new = seal(record.seq, record.ts_ms, record.kind, body, prev, record.writer)
            prev = new.hash
            out.append(new.to_line().encode() + b"\n")
        for path in list_segments(self.directory)[:-1]:
            path.unlink()
        self.put(out, renamed=renamed)

    def edit(self, index: int, line: int, change: Callable[[bytes], bytes]) -> None:
        path, lines = list_segments(self.directory)[index], self.lines(index)
        lines[line] = change(lines[line])
        path.write_bytes(b"".join(lines))

    def forge_more(self) -> None:
        """One more record, which follows the newest as it should."""
        newest = read_records(self.directory)[-1]
        more = seal(newest.seq + 1, newest.ts_ms, newest.kind, {"n": -1}, newest.hash, "1-forged")
        self.put([*self.lines(), more.to_line().encode() + b"\n"])

    def clear(self) -> None:
        for path in list_segments(self.directory):
            path.unlink()

    def head_missing(self) -> None:
        self.head.unlink()

    def head_junk(self) -> None:
        self.head.write_bytes(b"{}")

    def head_old(self) -> None:
        self.head.write_bytes(self.old_head)


def _with_writer(line: bytes, name: str | None) -> bytes:
    record = json.loads(line)
    record.pop("writer")
    if name is not None:
        record["writer"] = name
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def _swap(d: Disk) -> None:
    *rest, one, two = d.lines()
    d.put([*rest, two, one])


type Change = Callable[[Disk], object]
HARMLESS: dict[str, Change] = {
    "nothing": lambda _: None,
    "head-missing": Disk.head_missing,
    "head-junk": Disk.head_junk,
}
"""The records are all there; the next batch writes the head again."""
LOG_CHANGES: dict[str, Change] = {
    "cut": Disk.cut,
    "cut-renamed": lambda d: d.cut(renamed=True),
    "segment-removed": lambda d: d.last.unlink(),
    "rewritten": lambda d: d.forge(renamed=False),
    "rewritten-renamed": lambda d: d.forge(renamed=True),
    "all-removed": Disk.clear,
    "forged-behind": Disk.forge_more,
}
HEADS: dict[str, Change] = {
    "same": lambda _: None,
    "missing": Disk.head_missing,
    "junk": Disk.head_junk,
    "old": Disk.head_old,
}
CAUGHT: dict[str, tuple[Change, Change]] = {
    f"{name}-head-{head}": (change, then)
    for name, change in LOG_CHANGES.items()
    for head, then in HEADS.items()
} | {
    name: (change, HEADS["same"])
    for name, change in {
        "middle-segment-removed": lambda d: list_segments(d.directory)[-2].unlink(),
        "record-changed": lambda d: d.edit(-1, -1, lambda x: x.replace(b'"n":', b'"m":')),
        "old-record-changed": lambda d: d.edit(-2, 0, lambda x: x.replace(b'"n":', b'"m":')),
        "record-removed": lambda d: d.put([*d.lines()[:-2], d.lines()[-1]]),
        "record-repeated": lambda d: d.put([*d.lines(), d.lines()[-1]]),
        "records-swapped": _swap,
        "writer-changed": lambda d: d.edit(-1, -1, lambda x: _with_writer(x, "1-forged")),
        "writer-removed": lambda d: d.edit(-1, -1, lambda x: _with_writer(x, None)),
    }.items()
}


def opened(directory: Path, keep: int = 50) -> AuditLog:
    config = AuditConfig(segment_bytes=2500, keep_segments=keep, fsync_interval_ms=1_000_000)
    return AuditLog(directory, config, ManualClock(), KEY)


def write(log: AuditLog, *numbers: int) -> None:
    for number in numbers:
        log.append("decision", {"n": number})
        log.flush()


def write_batch(log: AuditLog, *numbers: int) -> None:
    with log._io_lock:  # keeps the writer thread from taking some of them earlier
        for number in numbers:
            log.append("decision", {"n": number})
    log.flush()


@pytest.fixture(autouse=True)
def no_power_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storage.os, "fsync", lambda _: None)


GATEWAYS = ["alone", "other-ended", "other-lives", "pruned-by-other"]


def running(directory: Path, gateways: str) -> tuple[Disk, AuditLog, AuditLog | None]:
    """A log of several segments; the gateway that is to go on, and another live one.
    With another one, that wrote the rest and this one saw none of it."""
    disk, keep = Disk(directory), 3 if gateways == "pruned-by-other" else 50
    mine = opened(directory)
    other = None if gateways == "alone" else opened(directory, keep)
    write_batch(mine, *range(MINE))
    disk.old_head = disk.head.read_bytes()
    for start in range(MINE, MINE + OTHERS, 8):
        write_batch(other or mine, *range(start, start + 8))
    while len(disk.lines()) < 3:  # how many fit into a segment depends on the pid
        write(other or mine, 0)
    assert len(list_segments(directory)) >= 3
    pruned = {r.body.get("n") for r in read_records(directory)}.isdisjoint({MINE - 1})
    assert pruned == (gateways == "pruned-by-other")
    if other is not None and gateways != "other-lives":  # so nothing is pruned any more
        other.close()
        other = None
    return disk, mine, other


@pytest.mark.parametrize("gateways", GATEWAYS)
@pytest.mark.parametrize("change", CAUGHT)
def test_a_changed_log_never_verifies_again(tmp_path: Path, change: str, gateways: str) -> None:
    """Not after the next record of a gateway that ran, nor after more of any gateway."""
    disk, mine, other = running(tmp_path, gateways)
    for step in CAUGHT[change]:
        step(disk)
    write(mine, 100)
    assert not verify_dir(tmp_path, KEY).ok
    write(mine, 101)
    if other is not None:
        write(other, 102)
        write(mine, 103)
    later = opened(tmp_path)
    write(later, 104)
    write(mine, 105)
    for log in (mine, other, later):
        if log is not None:
            log.close()
    assert not verify_dir(tmp_path, KEY).ok


@pytest.mark.parametrize("gateways", GATEWAYS)
@pytest.mark.parametrize("change", HARMLESS)
def test_a_log_with_all_its_records_goes_on(tmp_path: Path, change: str, gateways: str) -> None:
    disk, mine, _ = running(tmp_path, gateways)
    HARMLESS[change](disk)
    write(mine, 100)
    # Only ``head.json`` proves that a gateway, and nobody else, removed the last record.
    proven = change == "nothing" or gateways != "pruned-by-other"
    assert verify_dir(tmp_path, KEY).ok == proven


@pytest.mark.parametrize("head", HEADS)
def test_records_cut_back_to_the_own_last_one_are_missed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, head: str
) -> None:
    """A record that followed the own last one would leave a whole chain."""
    disk, one, two = Disk(tmp_path), opened(tmp_path), opened(tmp_path)
    write(one, 1)
    disk.old_head = disk.head.read_bytes()
    write(two, 2, 3)
    two.close()
    disk.put(disk.lines()[:1])
    HEADS[head](disk)
    with caplog.at_level(logging.ERROR):
        write(one, 4)
    write(one, 5)
    assert not verify_dir(tmp_path, KEY).ok
    assert caplog.text.count("somebody changed the audit log") == 1


@pytest.mark.parametrize("head", HEADS)
def test_the_own_records_under_another_name_are_not_followed(tmp_path: Path, head: str) -> None:
    disk, mine, _ = running(tmp_path, "alone")
    disk.put(disk.lines(), renamed=True)
    HEADS[head](disk)
    write(mine, 100, 101)
    assert not verify_dir(tmp_path, KEY).ok


def test_a_changed_log_is_not_followed_after_an_empty_turn(tmp_path: Path) -> None:
    disk, mine, _ = running(tmp_path, "alone")
    disk.cut(renamed=True)
    mine.rotate()  # takes a turn and writes no record
    write(opened(tmp_path), 100)
    write(mine, 101)
    assert not verify_dir(tmp_path, KEY).ok


# ---- a gateway that is killed --------------------------------------------------------


@pytest.mark.parametrize("cut", [None, 0, 1, 2, 3])
def test_records_of_a_killed_gateway_that_no_head_names_are_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: int | None
) -> None:
    """It noted what it was about to write, and got ``cut`` whole lines and a half out."""
    disk, live, other = Disk(tmp_path), opened(tmp_path), opened(tmp_path)
    write(live, 1)
    head, lock, during = disk.head.read_bytes(), tmp_path / LOCK_FILE, list[bytes]()
    monkeypatch.setattr(storage.os, "fsync", lambda _: during.append(lock.read_bytes()))
    write_batch(other, 2, 3, 4)
    other.close()
    disk.head.write_bytes(head)
    if cut is not None:  # else it was killed after its last write
        lock.write_bytes(during[0])
        lines = disk.lines()
        disk.put([*lines[: 1 + cut], *(line[:20] for line in lines[1 + cut : 2 + cut])])
    write(live, 5)
    found = [r.body["n"] for r in read_records(tmp_path)]
    assert found == [*range(1, 5 if cut is None else 2 + cut), 5]
    assert verify_dir(tmp_path, KEY).ok


def test_an_intent_is_there_before_the_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = opened(tmp_path)
    write(log, 1)
    seen: list[tuple[int, int, int]] = []
    real = AuditLog._open

    def spy(self: AuditLog) -> object:
        handle = real(self)

        class Handle:
            fileno = staticmethod(handle.fileno)
            close = staticmethod(handle.close)

            @staticmethod
            def write(data: bytes) -> int | None:
                intent = read_intent(tmp_path / LOCK_FILE, KEY)
                assert intent is not None
                seen.append((intent.base.seq, intent.last.seq, len(read_lines(tmp_path))))
                return handle.write(data)

        return Handle()

    monkeypatch.setattr(AuditLog, "_open", spy)
    write_batch(log, 2, 3)
    assert seen == [(0, 2, 1)]


@pytest.mark.parametrize("head", HEADS)
@pytest.mark.parametrize("left", [1, 2, 3])
def test_a_batch_cut_after_it_was_written_is_not_taken_for_an_interrupted_one(
    tmp_path: Path, left: int, head: str
) -> None:
    disk, live, other = Disk(tmp_path), opened(tmp_path), opened(tmp_path)
    write(live, 1)
    disk.old_head = disk.head.read_bytes()  # what the head was when the batch began
    write_batch(other, 2, 3, 4)
    other.close()
    disk.put(disk.lines()[:left])
    HEADS[head](disk)
    write(live, 5)
    assert not verify_dir(tmp_path, KEY).ok


def test_an_interrupted_batch_needs_a_genuine_head(tmp_path: Path) -> None:
    live, lock = opened(tmp_path), tmp_path / LOCK_FILE
    write(live, 1)
    newest = read_records(tmp_path)[-1]
    write_intent(lock, KEY, Intent(Head(0, newest.hash), Head(3, "f" * 64)))
    Disk(tmp_path).head_missing()
    write(live, 2)
    assert not verify_dir(tmp_path, KEY).ok


def read_lines(directory: Path) -> list[bytes]:
    return [x for p in list_segments(directory) for x in p.read_bytes().splitlines()]


# ---- what is signed ------------------------------------------------------------------


def test_the_head_names_what_was_pruned_and_signs_it(tmp_path: Path) -> None:
    disk, mine, _ = running(tmp_path, "pruned-by-other")
    write(mine, 100)  # carries it on
    signed = read_signed(tmp_path, KEY)
    assert signed is not None
    oldest = read_records(tmp_path)[0]
    assert signed.pruned == Head(oldest.seq - 1, oldest.prev_hash)
    write(opened(tmp_path), 101)  # and so does one that starts
    signed = read_signed(tmp_path, KEY)
    assert signed is not None
    assert signed.pruned is not None
    good = json.loads(disk.head.read_bytes())
    for bad in (
        {**good, "pruned": {**good["pruned"], "seq": 10_000}},
        {**good, "pruned": {**good["pruned"], "mac": "\xe9"}},
        {**good, "pruned": {**good["pruned"], "mac": good["mac"]}},
        {**good, "pruned": None},
    ):
        disk.head.write_text(json.dumps(bad))
        with pytest.raises(AnchorError):
            read_anchor(tmp_path, KEY)


@pytest.mark.parametrize("change", ["", "0:a 1:b", "x:a 1:b c", "changed"])
def test_an_intent_that_no_gateway_wrote_proves_nothing(tmp_path: Path, change: str) -> None:
    write(opened(tmp_path), 1)
    lock = tmp_path / LOCK_FILE
    raw = lock.read_bytes()
    assert read_intent(lock, KEY) is not None
    assert read_intent(lock, anchor_key(b"x" * 32)) is None
    text = raw[64:].replace(b" 0:", b" 7:") if change == "changed" else change.encode().ljust(512)
    lock.write_bytes(raw[:64] + text)
    assert read_intent(lock, KEY) is None


def test_the_first_record_of_an_empty_log_is_followed(tmp_path: Path) -> None:
    idle, busy = opened(tmp_path), opened(tmp_path)
    write(busy, 1)
    write(idle, 2)
    records: list[AuditRecord] = read_records(tmp_path)
    assert [r.seq for r in records] == [0, 1]
    assert records[0].prev_hash == GENESIS
    assert records[0].kind == AuditKind.DECISION
    assert verify_dir(tmp_path, KEY).ok


def test_only_the_key_makes_a_prune_believable(tmp_path: Path) -> None:
    """Without one, a writer whose last record is gone does not follow the others."""
    config = AuditConfig(segment_bytes=500, keep_segments=2)
    idle, busy = (AuditLog(tmp_path, config, ManualClock()) for _ in range(2))
    write(idle, 0)
    write(busy, *range(1, 12))
    write(idle, 100)
    assert not verify_dir(tmp_path).ok
