"""Audit log: random writes, rotations, prunes and crashes keep the chain verifiable (I8).

Every check also re-verifies the raw lines with the independent statement of
the hash rule in provgate.invariants, so the writer and the record module
cannot agree on a wrong hash.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import signal
import stat
import subprocess
import sys
import time
import tracemalloc
from collections.abc import Callable
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from provgate.audit import writer
from provgate.audit.anchor import HEAD_FILE, AnchorError, Head, anchor_key
from provgate.audit.record import GENESIS, AuditKind, seal
from provgate.audit.writer import (
    MAX_DEPTH,
    AuditBodyError,
    AuditClosedError,
    AuditCorruptError,
    AuditLog,
    AuditWriteError,
    check_body,
    list_segments,
    read_records,
    read_tail,
    verify_dir,
)
from provgate.clock import ManualClock
from provgate.config import AuditConfig
from provgate.invariants import i8_audit_chain_verifies

FAST = 1_000_000


def raw_records(directory: Path) -> list[dict]:
    out = []
    for path in list_segments(directory):
        for line in path.read_bytes().split(b"\n")[:-1]:
            out.append(json.loads(line))
    return out


def assert_verifies(directory: Path) -> None:
    result = verify_dir(directory)
    assert result.ok, result
    assert i8_audit_chain_verifies(raw_records(directory))
    assert result.records_checked == len(raw_records(directory))


def config(segment_bytes: int = 600, keep: int = 3, days: int = 90) -> AuditConfig:
    return AuditConfig(
        segment_bytes=segment_bytes, keep_segments=keep, keep_days=days, fsync_interval_ms=FAST
    )


bodies = st.fixed_dictionaries(
    {"n": st.integers(-5, 5)},
    optional={"s": st.text(max_size=12), "l": st.lists(st.booleans() | st.none(), max_size=3)},
)
operations = st.lists(
    st.one_of(
        st.tuples(st.just("write"), st.lists(bodies, min_size=1, max_size=6)),
        st.tuples(st.just("rotate")),
        st.tuples(st.just("crash"), st.floats(0.0, 1.0)),
        st.tuples(st.just("advance_days"), st.integers(1, 40)),
    ),
    max_size=25,
)


def crash(log: AuditLog, directory: Path, fraction: float) -> None:
    log.kill()
    segments = list_segments(directory)
    if not segments:
        return
    last = segments[-1]
    size = last.stat().st_size
    with last.open("r+b") as handle:
        handle.truncate(int(size * fraction))


@pytest.mark.slow
@given(st.integers(200, 1500), st.integers(2, 4), operations)
def test_random_interleavings_with_crashes_verify(
    tmp_path_factory, segment_bytes, keep, ops
) -> None:
    directory = tmp_path_factory.mktemp("audit")
    clock = ManualClock()
    cfg = config(segment_bytes, keep, days=30)
    log = AuditLog(directory, cfg, clock)
    for op in ops:
        if op[0] == "write":
            for body in op[1]:
                log.append("decision", body)
            log.flush()
        elif op[0] == "rotate":
            log.rotate()
        elif op[0] == "advance_days":
            clock.advance(op[1] * 86_400)
        else:
            crash(log, directory, op[1])
            assert_verifies(directory)
            log = AuditLog(directory, cfg, clock)
        assert_verifies(directory)
        assert len(list_segments(directory)) <= max(2, keep) + 1
    log.close()
    assert_verifies(directory)


def test_rotation_prunes_with_checkpoint(tmp_path: Path) -> None:
    log = AuditLog(tmp_path, config(segment_bytes=300, keep=2), ManualClock())
    for i in range(30):
        log.append("decision", {"i": i, "pad": "x" * 80})
    head = log.head
    log.close()
    segments = list_segments(tmp_path)
    assert len(segments) <= 3
    records = read_records(tmp_path)
    assert records[-1].hash == head
    decisions = [r.body["i"] for r in records if r.kind == AuditKind.DECISION]
    assert decisions == list(range(30 - len(decisions), 30))
    checkpoints = [r for r in records if r.kind == AuditKind.CHECKPOINT]
    assert checkpoints
    assert records[0].prev_hash != GENESIS
    assert records[0].prev_hash in {c.body["head_hash"] for c in checkpoints}
    assert_verifies(tmp_path)


def test_keep_days_prunes_old_segments(tmp_path: Path) -> None:
    clock = ManualClock()
    log = AuditLog(tmp_path, config(segment_bytes=10_000, keep=50, days=1), clock)
    log.append("decision", {"old": True})
    log.rotate()
    log.append("decision", {"old": True})
    log.rotate()
    clock.advance(2 * 86_400)
    log.append("decision", {"old": False})
    log.rotate()
    log.close()
    kinds = [(r.kind, r.body.get("old")) for r in read_records(tmp_path)]
    assert (AuditKind.DECISION, True) not in kinds
    assert_verifies(tmp_path)


def test_hash_rule_restated(tmp_path: Path) -> None:
    log = AuditLog(tmp_path, config(), ManualClock())
    log.append("config_load", {"mode": "A", "servers": ["mail"]})
    log.append("pin", {"server": "mail", "event": "approved"})
    log.close()
    records = raw_records(tmp_path)
    assert records[0]["prev_hash"] == GENESIS
    assert i8_audit_chain_verifies(records)
    records[1]["prev_hash"] = "f" * 64
    assert not i8_audit_chain_verifies(records)


def test_tamper_is_located(tmp_path: Path) -> None:
    log = AuditLog(tmp_path, config(segment_bytes=10_000), ManualClock())
    for i in range(5):
        log.append("decision", {"i": i})
    log.close()
    segment = list_segments(tmp_path)[0]
    lines = segment.read_text().splitlines()
    lines[2] = lines[2].replace('"i":2', '"i":7')
    segment.write_text("\n".join(lines) + "\n")
    result = verify_dir(tmp_path)
    assert (result.ok, result.bad_file, result.bad_line, result.bad_index) == (
        False,
        segment.name,
        3,
        2,
    )
    assert result.reason == "hash chain broken"


def test_pruned_prefix_without_checkpoint_is_unanchored(tmp_path: Path) -> None:
    log = AuditLog(tmp_path, config(segment_bytes=10_000, keep=50), ManualClock())
    log.append("decision", {"i": 0})
    log.rotate()
    log.append("decision", {"i": 1})
    log.close()
    list_segments(tmp_path)[0].unlink()
    result = verify_dir(tmp_path)
    assert not result.ok
    assert result.reason == "earliest record is not anchored"


def test_incomplete_line_in_closed_segment_is_bad(tmp_path: Path) -> None:
    log = AuditLog(tmp_path, config(segment_bytes=10_000), ManualClock())
    log.append("decision", {"i": 0})
    log.rotate()
    log.append("decision", {"i": 1})
    log.close()
    closed = list_segments(tmp_path)[0]
    closed.write_bytes(closed.read_bytes()[:-3])
    assert verify_dir(tmp_path).reason == "incomplete line in a closed segment"


def test_garbage_line_is_bad_and_blocks_recovery(tmp_path: Path) -> None:
    log = AuditLog(tmp_path, config(), ManualClock())
    log.append("decision", {"i": 0})
    log.close()
    with list_segments(tmp_path)[0].open("ab") as handle:
        handle.write(b"[1]\n")
    assert verify_dir(tmp_path).reason == "not a record"
    with pytest.raises(AuditCorruptError):
        AuditLog(tmp_path, config(), ManualClock())
    with pytest.raises(AuditCorruptError):
        read_records(tmp_path)


def test_torn_tail_is_ignored_then_repaired(tmp_path: Path) -> None:
    log = AuditLog(tmp_path, config(), ManualClock())
    log.append("decision", {"i": 0})
    log.close()
    with list_segments(tmp_path)[0].open("ab") as handle:
        handle.write(b'{"seq":1,"ts')
    result = verify_dir(tmp_path)
    assert result.ok
    assert result.torn_tail
    log = AuditLog(tmp_path, config(), ManualClock())
    log.append("decision", {"i": 1})
    log.close()
    assert not verify_dir(tmp_path).torn_tail
    assert [r.seq for r in read_records(tmp_path)] == [0, 1]


@pytest.mark.parametrize("body", [{"x": 1.5}, {"x": [1, {"y": 2.0}]}, {"x": object()}])
def test_floats_and_foreign_values_are_rejected(tmp_path: Path, body) -> None:
    log = AuditLog(tmp_path, config(), ManualClock())
    with pytest.raises(AuditBodyError):
        log.append("decision", body)
    with pytest.raises(AuditBodyError):
        log.append("decision", {1: "x"})  # type: ignore[dict-item]
    with pytest.raises(AuditBodyError):
        log.append("nonsense", {})
    log.close()
    with pytest.raises(AuditClosedError):
        log.append("decision", {})


def test_tail_and_modes(tmp_path: Path) -> None:
    directory = tmp_path / "audit"
    log = AuditLog(directory, config(segment_bytes=200, keep=50), ManualClock())
    for i in range(12):
        log.append("decision", {"i": i})
    assert [r.body["i"] for r in log.tail(3)] == [9, 10, 11]
    assert len(log.tail(100)) == 12
    assert log.tail(0) == []
    assert log.head == log.tail(1)[0].hash
    log.close()
    assert read_tail(directory, 2)[-1].body == {"i": 11}
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in list_segments(directory))


def test_background_writer_flushes_without_close(tmp_path: Path) -> None:
    cfg = AuditConfig(segment_bytes=10_000, fsync_interval_ms=5)
    log = AuditLog(tmp_path, cfg, ManualClock())
    for i in range(50):
        log.append("decision", {"i": i})
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and len(read_records(tmp_path)) < 50:
        time.sleep(0.01)
    assert len(read_records(tmp_path)) == 50
    log.close()
    assert_verifies(tmp_path)


def test_verify_empty_and_missing_directory(tmp_path: Path) -> None:
    assert verify_dir(tmp_path / "none").ok
    assert verify_dir(tmp_path).records_checked == 0


_WRITER = """
import sys, time
from pathlib import Path
from provgate.audit.writer import AuditLog
from provgate.clock import SystemClock
from provgate.config import AuditConfig
log = AuditLog(Path(sys.argv[1]), AuditConfig(segment_bytes=4096, keep_segments=3,
               fsync_interval_ms=5), SystemClock())
i = 0
while True:
    log.append("decision", {"i": i, "pad": "p" * (i % 97)})
    i += 1
    if i % 64 == 0:
        time.sleep(0.001)
"""


@pytest.mark.slow
def test_sigkill_crash_mid_batch_leaves_a_valid_prefix(tmp_path: Path) -> None:
    proc = subprocess.Popen([sys.executable, "-c", _WRITER, str(tmp_path)], env=dict(os.environ))
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and len(list_segments(tmp_path)) < 4:
            time.sleep(0.02)
        time.sleep(0.05)
    finally:
        proc.send_signal(signal.SIGKILL)
        proc.wait()
    assert len(list_segments(tmp_path)) >= 3, "the writer never rotated"
    result = verify_dir(tmp_path)
    assert result.ok, result
    assert result.records_checked > 0
    assert i8_audit_chain_verifies(raw_records(tmp_path))
    log = AuditLog(tmp_path, config(segment_bytes=4096, keep=3), ManualClock())
    log.append("context_reset", {"context": "c1"})
    log.close()
    assert_verifies(tmp_path)


_BLOCKED_SEAL = """
import sys, time
from pathlib import Path
import provgate.audit.writer as writer
from provgate.audit.anchor import anchor_key
from provgate.clock import SystemClock
from provgate.config import AuditConfig
directory, stop_at = Path(sys.argv[1]), int(sys.argv[2])
def mark(name, text):
    (directory / (name + ".tmp")).write_text(text)
    (directory / (name + ".tmp")).rename(directory / name)
real_seal = writer.seal
def seal(seq, *rest):
    if seq == stop_at:
        mark("sealing", str(seq))
        time.sleep(3600)
    return real_seal(seq, *rest)
writer.seal = seal
log = writer.AuditLog(directory, AuditConfig(segment_bytes=4096, keep_segments=3,
                      fsync_interval_ms=5), SystemClock(), anchor_key=anchor_key(b"s" * 32))
for i in range(stop_at + 200):
    log.append("decision", {"i": i, "pad": "p" * (i % 97)})
    if i % 16 == 0:
        time.sleep(0.001)
mark("queued", "done")
time.sleep(3600)
"""


def contiguous(values: list[int]) -> bool:
    return values == list(range(values[0], values[0] + len(values))) if values else True


@pytest.mark.slow
@pytest.mark.parametrize("stop_at", [0, 1, 37, 300])
def test_crash_between_enqueue_and_hash_leaves_whole_records(tmp_path: Path, stop_at: int) -> None:
    """ADR 0062: the writer thread is stopped while it hashes record ``stop_at``,
    with more records queued behind it, and the process is killed. Every record
    is either absent or present and valid, and the chain and anchor verify."""
    proc = subprocess.Popen(
        [sys.executable, "-c", _BLOCKED_SEAL, str(tmp_path), str(stop_at)], env=dict(os.environ)
    )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not (
            (tmp_path / "sealing").exists() and (tmp_path / "queued").exists()
        ):
            time.sleep(0.01)
    finally:
        proc.send_signal(signal.SIGKILL)
        proc.wait()
    assert (tmp_path / "sealing").read_text() == str(stop_at)
    assert (tmp_path / "queued").exists(), "the hot path blocked behind the writer"
    result = verify_dir(tmp_path, KEY)
    assert result.ok, result
    records = read_records(tmp_path)
    seqs = [r.seq for r in records]
    assert contiguous(seqs)
    assert all(seq < stop_at for seq in seqs)
    decisions = [r.body["i"] for r in records if r.kind == AuditKind.DECISION]
    assert contiguous(decisions)
    assert i8_audit_chain_verifies(raw_records(tmp_path))
    log = AuditLog(tmp_path, config(segment_bytes=4096, keep=3), ManualClock(), anchor_key=KEY)
    log.append("context_reset", {"context": "c1"})
    log.close()
    assert verify_dir(tmp_path, KEY).ok
    kept_or_named_as_pruned(tmp_path, seqs[-1] + 1 if seqs else 0)


def kept_or_named_as_pruned(directory: Path, seq: int) -> bool:
    """The context reset has number ``seq``, or a checkpoint says that it was pruned: when
    the checkpoint needs a segment of its own, three segments have no room for the one
    before it. True when the record is there."""
    records = read_records(directory)
    found = [r.seq for r in records if r.kind == AuditKind.CONTEXT_RESET]
    named = [r.body["head_seq"] for r in records if r.kind == AuditKind.CHECKPOINT]
    assert found == [seq] or (found == [] and max(named) >= seq)
    return bool(found)


def test_a_record_is_only_missing_when_a_checkpoint_says_it_was_pruned(tmp_path: Path) -> None:
    """A log of many segments, as a killed writer can leave it, opened to keep ``keep``."""
    kept = {3: set[bool](), 4: set[bool]()}
    for keep, seen in kept.items():
        for count in range(203, 210):
            directory = tmp_path / f"{keep}-{count}"
            log = AuditLog(directory, config(4096, keep=50), ManualClock(), anchor_key=KEY)
            for i in range(count):
                log.append("decision", {"i": i, "pad": "p" * (i % 97)})
            log.close()
            log = AuditLog(directory, config(4096, keep), ManualClock(), anchor_key=KEY)
            log.append("context_reset", {"context": "c1"})
            log.close()
            assert verify_dir(directory, KEY).ok
            seen.add(kept_or_named_as_pruned(directory, count))
    assert kept == {3: {True, False}, 4: {True}}


def peak_memory_of_a_flood(directory: Path, count: int) -> int:
    """The most memory that ``count`` records need when they come without a pause and the
    writer thread writes all the time. Every record must be on disk in the end."""
    limits = AuditConfig(segment_bytes=16 * 1024 * 1024, fsync_interval_ms=5)
    log = AuditLog(directory, limits, ManualClock())
    tracemalloc.start()
    try:
        for i in range(count):
            log.append("decision", {"i": i, "pad": "p" * 200})
        log.close()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    result = verify_dir(directory)
    assert result.ok, result
    assert result.records_checked == count
    return peak


def test_a_flood_of_records_needs_no_more_memory_than_a_short_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0083: when calls come faster than the disk takes records, ``append`` waits.
    Six times the records may not need twice the memory."""
    real = os.fsync

    def slow(fd: int) -> None:
        time.sleep(0.25)
        real(fd)

    monkeypatch.setattr(writer.os, "fsync", slow)
    short = peak_memory_of_a_flood(tmp_path / "short", 2_000)
    long = peak_memory_of_a_flood(tmp_path / "long", 12_000)
    assert long < 2 * short, (short, long)


# ---- keyed head anchor (ADR 0051) ---------------------------------------------------

KEY = anchor_key(b"s" * 32)


def keyed_log(directory: Path, segment_bytes: int = 10_000, keep: int = 50) -> AuditLog:
    return AuditLog(directory, config(segment_bytes, keep), ManualClock(), anchor_key=KEY)


def write_records(log: AuditLog, count: int) -> None:
    for i in range(count):
        log.append("decision", {"i": i})
    log.flush()


def drop_newest_lines(directory: Path, count: int) -> None:
    last = list_segments(directory)[-1]
    lines = last.read_bytes().split(b"\n")[:-1]
    last.write_bytes(b"".join(line + b"\n" for line in lines[:-count]))


def test_deleting_the_newest_records_is_detected_with_the_key(tmp_path: Path) -> None:
    log = keyed_log(tmp_path)
    write_records(log, 10)
    log.close()
    assert verify_dir(tmp_path, KEY).ok
    drop_newest_lines(tmp_path, 3)
    assert verify_dir(tmp_path).ok  # the plain chain cannot see a shorter log
    result = verify_dir(tmp_path, KEY)
    assert not result.ok
    assert result.reason == "head anchor names a record not in the log"


def test_rewriting_the_whole_log_is_detected_with_the_key(tmp_path: Path) -> None:
    log = keyed_log(tmp_path)
    write_records(log, 5)
    log.close()
    records = read_records(tmp_path)
    prev, lines = GENESIS, []
    for record in records:
        body = {**record.body, "i": 99} if record.seq == 2 else record.body
        forged = seal(record.seq, record.ts_ms, record.kind, body, prev)
        lines.append(forged.to_line() + "\n")
        prev = forged.hash
    list_segments(tmp_path)[0].write_text("".join(lines))
    assert verify_dir(tmp_path).ok
    assert verify_dir(tmp_path, KEY).reason == "head anchor names a record not in the log"


def test_a_forged_or_missing_anchor_fails(tmp_path: Path) -> None:
    log = keyed_log(tmp_path)
    write_records(log, 3)
    log.close()
    head = json.loads((tmp_path / HEAD_FILE).read_text())
    assert verify_dir(tmp_path, KEY).head == Head(head["seq"], head["hash"])
    assert verify_dir(tmp_path, anchor_key(b"t" * 32)).reason == "head anchor MAC does not verify"
    (tmp_path / HEAD_FILE).write_text(json.dumps({**head, "seq": 1}))
    assert verify_dir(tmp_path, KEY).reason == "head anchor MAC does not verify"
    (tmp_path / HEAD_FILE).unlink()
    assert verify_dir(tmp_path, KEY).reason == "head anchor missing"
    (tmp_path / HEAD_FILE).write_text("[")
    assert verify_dir(tmp_path, KEY).reason == "head anchor is not JSON"


def test_expected_head_detects_a_rollback_with_an_old_anchor(tmp_path: Path) -> None:
    log = keyed_log(tmp_path)
    write_records(log, 4)
    old_anchor = (tmp_path / HEAD_FILE).read_bytes()
    write_records(log, 4)
    log.close()
    recorded = verify_dir(tmp_path, KEY).head
    assert recorded is not None
    assert Head.parse(recorded.text()) == recorded
    drop_newest_lines(tmp_path, 4)
    (tmp_path / HEAD_FILE).write_bytes(old_anchor)
    assert verify_dir(tmp_path, KEY).ok  # an old anchor replayed with an old log
    assert verify_dir(tmp_path, KEY, recorded).reason == "expected head not in the log"
    with pytest.raises(AnchorError):
        Head.parse("12:xyz")


def test_keyed_pruning_keeps_the_anchor_valid(tmp_path: Path) -> None:
    log = keyed_log(tmp_path, segment_bytes=300, keep=2)
    for _ in range(20):
        write_records(log, 3)
        assert verify_dir(tmp_path, KEY).ok
        log.rotate()
        assert verify_dir(tmp_path, KEY).ok
    log.close()
    assert len(list_segments(tmp_path)) <= 3
    assert verify_dir(tmp_path, KEY).anchored


def tear(log: AuditLog, directory: Path, fragment: bytes) -> None:
    """A crash: queued records are lost and the open segment ends in a partial line."""
    log.kill()
    segments = list_segments(directory)
    if segments:
        with segments[-1].open("ab") as handle:
            handle.write(fragment)


@pytest.mark.slow
@given(st.integers(200, 1500), st.integers(2, 4), operations, st.binary(max_size=40))
def test_keyed_interleavings_with_crashes_verify_against_the_anchor(
    tmp_path_factory, segment_bytes, keep, ops, fragment
) -> None:
    directory = tmp_path_factory.mktemp("audit")
    clock = ManualClock()
    cfg = config(segment_bytes, keep, days=30)
    log = AuditLog(directory, cfg, clock, anchor_key=KEY)
    fragment = fragment.replace(b"\n", b"x")
    for op in ops:
        if op[0] == "write":
            for body in op[1]:
                log.append("decision", body)
            log.flush()
        elif op[0] == "rotate":
            log.rotate()
        elif op[0] == "advance_days":
            clock.advance(op[1] * 86_400)
        else:
            tear(log, directory, fragment)
            result = verify_dir(directory, KEY)
            assert result.ok, result
            log = AuditLog(directory, cfg, clock, anchor_key=KEY)
        result = verify_dir(directory, KEY)
        assert result.ok, result
        assert len(list_segments(directory)) <= max(2, keep) + 1
    log.close()
    assert verify_dir(directory, KEY).ok


_KEYED_WRITER = """
import sys, time
from pathlib import Path
from provgate.audit.anchor import anchor_key
from provgate.audit.writer import AuditLog
from provgate.clock import SystemClock
from provgate.config import AuditConfig
log = AuditLog(Path(sys.argv[1]), AuditConfig(segment_bytes=4096, keep_segments=3,
               fsync_interval_ms=5), SystemClock(), anchor_key=anchor_key(b"s" * 32))
i = 0
while True:
    log.append("decision", {"i": i, "pad": "p" * (i % 97)})
    i += 1
    if i % 64 == 0:
        time.sleep(0.001)
"""


@pytest.mark.slow
def test_sigkill_crash_keyed_writer_leaves_a_valid_anchor(tmp_path: Path) -> None:
    proc = subprocess.Popen(
        [sys.executable, "-c", _KEYED_WRITER, str(tmp_path)], env=dict(os.environ)
    )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and len(list_segments(tmp_path)) < 4:
            time.sleep(0.02)
        time.sleep(0.05)
    finally:
        proc.send_signal(signal.SIGKILL)
        proc.wait()
    result = verify_dir(tmp_path, KEY)
    assert result.ok, result
    assert result.anchored
    log = AuditLog(tmp_path, config(segment_bytes=4096, keep=3), ManualClock(), anchor_key=KEY)
    log.append("context_reset", {"context": "c1"})
    log.close()
    assert verify_dir(tmp_path, KEY).ok


def test_records_appended_during_a_checkpoint_do_not_block_pruning(tmp_path: Path) -> None:
    """A writer thread appending while a prune writes its checkpoint (the batch rolls
    several segments past the anchored record) must not leave the log over its bound."""
    log = keyed_log(tmp_path, segment_bytes=300, keep=2)
    write_records(log, 6)
    original = log._write_checkpoint

    def concurrent_appends(pruned: list) -> None:  # type: ignore[type-arg]
        log._write_checkpoint = original  # type: ignore[method-assign]
        for i in range(6):
            log.append("decision", {"i": i, "pad": "p" * 200})
        original(pruned)

    log._write_checkpoint = concurrent_appends  # type: ignore[method-assign]
    write_records(log, 6)
    assert len(list_segments(tmp_path)) <= 3
    assert verify_dir(tmp_path, KEY).ok
    log.close()


def test_new_keyed_log_is_anchored_at_genesis_before_any_flush(tmp_path: Path) -> None:
    """A writer killed after records reach disk but before its opening anchor
    still verifies; the empty log was anchored at GENESIS when it was created."""
    keyed_log(tmp_path).kill()
    assert verify_dir(tmp_path, KEY).ok
    unanchored = AuditLog(tmp_path, config(segment_bytes=10_000, keep=50), ManualClock())
    write_records(unanchored, 3)
    unanchored.kill()
    assert verify_dir(tmp_path, KEY).ok
    (tmp_path / HEAD_FILE).unlink()
    assert verify_dir(tmp_path, KEY).reason == "head anchor missing"


# ---- unserialisable bodies and writer failures (ADR 0062) ----------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"context_id": "eve\ud800"},
        {"\udfff": "x"},
        {"x": ["ok", {"y": "\ud83d"}]},
        {"x": 10**5000},
        {"x": [-(10**5000)]},
    ],
)
def test_bodies_canonical_json_cannot_encode_are_rejected_on_append(
    tmp_path: Path, body: dict
) -> None:
    log = AuditLog(tmp_path, config(), ManualClock(), anchor_key=b"k" * 32)
    log.append("context_reset", {"context_id": "a"})
    with pytest.raises(AuditBodyError):
        log.append("context_reset", body)
    log.append("context_reset", {"context_id": "b"})
    log.close()
    assert [r.body for r in read_records(tmp_path)] == [{"context_id": "a"}, {"context_id": "b"}]
    assert verify_dir(tmp_path, b"k" * 32).ok


def test_nesting_deeper_than_the_limit_is_rejected(tmp_path: Path) -> None:
    def nested(depth: int) -> dict:
        body: dict = {}
        for _ in range(depth):
            body = {"x": [body]}
        return body

    check_body(nested(MAX_DEPTH // 2 - 1))
    with pytest.raises(AuditBodyError):
        check_body(nested(MAX_DEPTH))
    with pytest.raises(AuditBodyError):
        check_body(nested(100_000))


def test_text_check_accepts_what_canonical_json_encodes() -> None:
    check_body({"name": "café \U0001f600", "kéy": ["中"], "n": 10**100})


WRITER = AuditConfig(segment_bytes=10_000, fsync_interval_ms=5)


def wait_until(predicate: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not predicate():
        time.sleep(0.01)
    assert predicate()


def assert_failed_closed(log: AuditLog, directory: Path, key: bytes | None) -> None:
    """Every later append and every flush raises, and what is on disk verifies
    with the head the log reports as written."""
    with pytest.raises(AuditWriteError):
        log.append("context_reset", {"context_id": "later"})
    with pytest.raises(AuditWriteError):
        log.flush()
    with pytest.raises(AuditWriteError):
        _ = log.head
    with pytest.raises(AuditWriteError):
        log.close()
    assert log.failed
    result = verify_dir(directory, key)
    assert result.ok, result
    assert "later" not in repr(read_records(directory))


def test_a_record_the_writer_cannot_serialise_fails_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A body that got past the check (here the check is switched off) and then
    fails on the writer thread fails the log instead of killing the thread with
    the head moved past unwritten records."""
    key = b"k" * 32
    log = AuditLog(tmp_path, WRITER, ManualClock(), anchor_key=key)
    log.append("context_reset", {"context_id": "a"})
    log.flush()
    written = log.head
    monkeypatch.setattr(writer, "check_body", lambda body: None)
    with log._io_lock:  # one batch: b, the poison, c
        log.append("context_reset", {"context_id": "b"})
        log.append("context_reset", {"context_id": "eve\ud800"})
        log.append("context_reset", {"context_id": "c"})
    assert log._thread is not None
    wait_until(lambda: log.failed)
    log._thread.join(5)
    assert not log._thread.is_alive()
    assert log._head == written
    assert_failed_closed(log, tmp_path, key)
    assert [r.body for r in read_records(tmp_path)] == [{"context_id": "a"}]


def test_a_failed_fsync_fails_the_log_and_keeps_the_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = b"k" * 32
    log = AuditLog(tmp_path, WRITER, ManualClock(), anchor_key=key)
    log.append("context_reset", {"context_id": "a"})
    log.flush()
    written = log.head

    def no_space(fd: int) -> None:
        raise OSError(errno.ENOSPC, "no space left on device")

    monkeypatch.setattr(writer.os, "fsync", no_space)
    log.append("context_reset", {"context_id": "b"})
    wait_until(lambda: log.failed)
    monkeypatch.undo()
    assert log._head == written
    assert_failed_closed(log, tmp_path, key)
    reopened = AuditLog(tmp_path, WRITER, ManualClock(), anchor_key=key)
    reopened.append("context_reset", {"context_id": "after restart"})
    reopened.close()
    assert verify_dir(tmp_path, key).ok


def test_the_writer_thread_logs_why_it_stopped_without_record_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    log = AuditLog(tmp_path, WRITER, ManualClock())

    def no_space(fd: int) -> None:
        raise OSError(errno.ENOSPC, "no space left on device")

    monkeypatch.setattr(writer.os, "fsync", no_space)
    with caplog.at_level(logging.ERROR, logger=writer.__name__):
        log.append("context_reset", {"context_id": "private-context"})
        wait_until(lambda: log.failed)
        assert log._thread is not None
        log._thread.join(5)
    monkeypatch.undo()
    (message,) = [r.getMessage() for r in caplog.records if r.name == writer.__name__]
    assert "OSError ENOSPC: no space left on device" in message
    assert "private-context" not in message


class _Interrupt(BaseException):
    pass


def test_an_interrupt_while_writing_fails_the_log_and_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = AuditLog(tmp_path, WRITER, ManualClock())
    monkeypatch.setattr(writer.AuditLog, "_ensure_thread", lambda self: None)

    def interrupted(fd: int) -> None:
        raise _Interrupt

    monkeypatch.setattr(writer.os, "fsync", interrupted)
    log.append("context_reset", {"context_id": "a"})
    with pytest.raises(_Interrupt):
        log.flush()
    monkeypatch.undo()
    assert_failed_closed(log, tmp_path, None)


def test_a_failed_write_on_flush_raises_to_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = AuditLog(tmp_path, WRITER, ManualClock())
    monkeypatch.setattr(writer.AuditLog, "_ensure_thread", lambda self: None)

    def io_error(fd: int) -> None:
        raise OSError(errno.EIO, "input/output error")

    monkeypatch.setattr(writer.os, "fsync", io_error)
    log.append("context_reset", {"context_id": "a"})
    with pytest.raises(AuditWriteError):
        log.flush()
    monkeypatch.undo()
    assert_failed_closed(log, tmp_path, None)


def test_close_says_that_writing_failed_when_the_disk_is_full(tmp_path: Path) -> None:
    """A small record stays in the file's buffer, so closing the file fails once more."""
    log = AuditLog(tmp_path, config(), ManualClock())
    (tmp_path / writer.segment_name(0)).symlink_to("/dev/full")
    log.append("decision", {"n": 1})
    with pytest.raises(AuditWriteError):
        log.close()


def test_a_log_with_an_outcome_record_verifies(tmp_path: Path) -> None:
    log = AuditLog(tmp_path, config(), ManualClock())
    log.append("decision", {"decision_id": "d"})
    log.append("outcome", {"decision_id": "d", "code": "PG_OUTCOME_UNKNOWN"})
    log.close()
    assert_verifies(tmp_path)
    assert [r["kind"] for r in raw_records(tmp_path)] == ["decision", "outcome"]
