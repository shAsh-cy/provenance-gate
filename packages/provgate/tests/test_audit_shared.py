"""One audit log written by several processes at once (ADR 0082)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from provgate.audit import writer
from provgate.audit.anchor import HEAD_FILE, Head, Intent, anchor_key, write_anchor, write_intent
from provgate.audit.record import GENESIS, AuditKind, AuditRecord, seal
from provgate.audit.writer import (
    LOCK_FILE,
    AuditLog,
    AuditWriteError,
    check_recovery,
    list_segments,
    read_records,
    read_tail,
    segment_name,
    verify_dir,
)
from provgate.clock import ManualClock
from provgate.config import AuditConfig
from provgate.storage import LockTimeoutError, file_lock

KEY = anchor_key(b"s" * 32)
BROKEN = "hash chain broken"


def opened(directory: Path, segment_bytes: int = 100_000, keep: int = 1000) -> AuditLog:
    cfg = AuditConfig(segment_bytes=segment_bytes, keep_segments=keep, fsync_interval_ms=1_000_000)
    return AuditLog(directory, cfg, ManualClock(), anchor_key=KEY)


def write(log: AuditLog, *numbers: int) -> None:
    for number in numbers:
        log.append("decision", {"n": number})
    log.flush()


def numbers(directory: Path) -> list[int]:
    return [int(str(r.body["n"])) for r in read_records(directory) if "n" in r.body]


def seqs(directory: Path) -> list[int]:
    return [r.seq for r in read_records(directory)]


# ---- several writers in turn ---------------------------------------------------------


def test_writers_take_turns_on_one_chain_and_name_themselves(tmp_path: Path) -> None:
    one, two = opened(tmp_path), opened(tmp_path)
    write(one, 1)
    write(two, 2)
    write(two, 3)
    write(one, 4)
    one.append("decision", {"n": 5})
    two.close()
    one.close()
    assert numbers(tmp_path) == [1, 2, 3, 4, 5]
    assert seqs(tmp_path) == [0, 1, 2, 3, 4]
    writers = [r.writer for r in read_records(tmp_path)]
    assert writers[0] == writers[3] == writers[4] != writers[1] == writers[2]
    assert str(writers[0]).startswith(f"{os.getpid()}-")
    assert verify_dir(tmp_path, KEY).ok


writer_steps = st.lists(
    st.tuples(
        st.integers(0, 2),
        st.sampled_from(["write", "write", "write", "rotate", "crash", "reopen", "unanchored"]),
        st.integers(1, 5),
    ),
    max_size=30,
)


@pytest.mark.slow
@given(st.integers(300, 1500), st.integers(2, 4), writer_steps)
def test_no_order_of_writers_and_crashes_breaks_the_log(
    tmp_path_factory: pytest.TempPathFactory,
    segment_bytes: int,
    keep: int,
    steps: list[tuple[int, str, int]],
) -> None:
    """Every record whose flush returned is there once, unless its segment was pruned."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(writer.os, "fsync", lambda _: None)  # no power fails here
        directory = tmp_path_factory.mktemp("audit")
        logs = [opened(directory, segment_bytes, keep) for _ in range(3)]
        count = 0
        flushed: list[int] = []
        for which, step, size in steps:
            log = logs[which]
            if step == "write":
                batch = list(range(count, count + size))
                count += size
                write(log, *batch)
                flushed += batch
            elif step == "rotate":
                log.rotate()
            elif step == "unanchored":  # killed between the records and the anchor
                behind = (directory / HEAD_FILE).read_bytes()
                write(log, count)
                flushed.append(count)
                count += 1
                if not any(r.kind == AuditKind.CHECKPOINT for r in read_tail(directory, 3)):
                    (directory / HEAD_FILE).write_bytes(behind)
            else:
                log.append("decision", {"written": "maybe"})
                log.kill()
                paths = list_segments(directory)
                if step == "crash" and paths:
                    with paths[-1].open("ab") as handle:
                        handle.write(b'{"seq":1,"ts_m')
                assert verify_dir(directory, KEY).ok
                logs[which] = opened(directory, segment_bytes, keep)
            result = verify_dir(directory, KEY)
            assert result.ok, result
            kept = numbers(directory)
            assert kept == flushed[len(flushed) - len(kept) :]
            assert len(list_segments(directory)) <= keep + 1
        for log in logs:
            log.close()
        assert verify_dir(directory, KEY).ok


def test_an_idle_writer_goes_on_after_its_segments_were_pruned(tmp_path: Path) -> None:
    idle, busy = opened(tmp_path, 1500, 3), opened(tmp_path, 1500, 3)
    write(idle, 0)
    for number in range(1, 30):
        write(busy, number)
    assert min(numbers(tmp_path)) > 0
    write(idle, 30)
    write(busy, 31)
    assert numbers(tmp_path)[-3:] == [29, 30, 31]
    assert verify_dir(tmp_path, KEY).ok


# ---- processes -----------------------------------------------------------------------

_FLOOD = """
import os, sys, time
from pathlib import Path
from provgate.audit.anchor import anchor_key
from provgate.audit.writer import AuditLog
from provgate.clock import SystemClock
from provgate.config import AuditConfig
directory, name, seconds, segment = Path(sys.argv[1]), sys.argv[2], *map(float, sys.argv[3:5])
log = AuditLog(directory, AuditConfig(segment_bytes=int(segment), keep_segments=10_000,
               fsync_interval_ms=5), SystemClock(), anchor_key=anchor_key(b"s" * 32))
end, i = time.monotonic() + seconds, 0
while time.monotonic() < end:
    log.append("decision", {"by": name, "i": i, "pad": "p" * (i % 97)})
    i += 1
    if i % 8 == 0:
        time.sleep(0.004)
log.close()
print(i)
"""


def flood(directory: Path, name: str, seconds: float, segment: int) -> subprocess.Popen[str]:
    argv = [sys.executable, "-c", _FLOOD, str(directory), name, str(seconds), str(segment)]
    return subprocess.Popen(argv, stdout=subprocess.PIPE, text=True)


@pytest.mark.slow
@pytest.mark.parametrize("round_", range(20))
def test_processes_that_write_at_once_and_are_killed_leave_one_whole_log(
    tmp_path: Path, round_: int
) -> None:
    """Every record of the processes that end by themselves is there, and those that are
    killed leave a gapless beginning. Reading meanwhile always succeeds."""
    segment = 200_000 if round_ % 2 else 10_000_000
    stay = [flood(tmp_path, f"stay{i}", 1.5, segment) for i in range(2)]
    killed = [flood(tmp_path, f"killed{i}", 60, segment) for i in range(2)]
    try:
        until(lambda: {"killed0", "killed1"} <= {r.body["by"] for r in read_tail(tmp_path, 4000)})
        for process in killed:
            result = verify_dir(tmp_path, KEY)
            assert result.ok, f"the log is broken: {result}"
            assert read_tail(tmp_path, 5)
            time.sleep(0.013 * round_)
            process.kill()
            process.wait()
        try:
            written = [int(process.communicate(timeout=120)[0] or -1) for process in stay]
        except subprocess.TimeoutExpired:
            pytest.fail("timed out: a writer that ends by itself did not within 120 s")
        assert -1 not in written, "a writer that nobody killed has failed"
    finally:
        for process in (*stay, *killed):
            process.kill()
            process.communicate()
    result = verify_dir(tmp_path, KEY)
    assert result.ok, f"the log is broken: {result}"
    assert result.anchored
    found: dict[object, list[object]] = defaultdict(list)
    names: dict[object, set[str | None]] = defaultdict(set)
    for record in read_records(tmp_path):
        found[record.body["by"]].append(record.body["i"])
        names[record.body["by"]].add(record.writer)
    assert all(found[k] == list(range(len(found[k]))) for k in found)
    assert [len(found["stay0"]), len(found["stay1"])] == written
    assert len(set.union(*names.values())) == len(names) == 4


def until(condition: Callable[[], object], seconds: float = 60.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"timed out: not reached within {seconds:.0f} s"
        time.sleep(0.01)


_HOLDER = """
import sys, time
from pathlib import Path
from provgate.storage import file_lock
directory = Path(sys.argv[1])
with file_lock(directory / "lock"):
    with sorted(directory.glob("*.jsonl"))[-1].open("ab") as handle:
        handle.write(b'{"body":{"n":7},"ha')
    print("held", flush=True)
    time.sleep(3600)
"""


def holder(directory: Path) -> subprocess.Popen[bytes]:
    process = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(directory)], stdout=subprocess.PIPE
    )
    assert process.stdout is not None
    assert process.stdout.readline() == b"held\n"
    return process


@pytest.mark.slow
def test_a_process_killed_with_the_lock_in_the_middle_of_a_line(tmp_path: Path) -> None:
    log = opened(tmp_path)
    write(log, 1)
    process = holder(tmp_path)
    try:
        log.append("decision", {"n": 2})
        time.sleep(0.1)
        assert not list_segments(tmp_path)[0].read_bytes().endswith(b"\n")
    finally:
        process.send_signal(signal.SIGKILL)
        process.communicate()
    log.flush()
    assert numbers(tmp_path) == [1, 2]
    result = verify_dir(tmp_path, KEY)
    assert result.ok
    assert not result.torn_tail


@pytest.mark.slow
def test_a_process_that_keeps_the_lock_fails_the_others_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = opened(tmp_path)
    write(log, 1)
    monkeypatch.setattr(writer, "LOCK_WAIT_SECONDS", 0.2)
    process = holder(tmp_path)
    try:
        log.append("decision", {"n": 2})
        with pytest.raises(AuditWriteError) as caught:
            log.close()
        assert "keeps it locked" in str(caught.value.__cause__ or caught.value.__context__)
        with pytest.raises(AuditWriteError):
            log.append("decision", {"n": 3})
        with pytest.raises(LockTimeoutError):
            verify_dir(tmp_path, KEY)
    finally:
        process.kill()
        process.communicate()
    assert verify_dir(tmp_path, KEY).ok


_LIMITED = """
import resource, signal, sys
from pathlib import Path
from provgate.audit.anchor import anchor_key
from provgate.audit.writer import AuditLog, AuditWriteError
from provgate.clock import SystemClock
from provgate.config import AuditConfig
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
log = AuditLog(Path(sys.argv[1]), AuditConfig(), SystemClock(), anchor_key=anchor_key(b"s" * 32))
log.append("decision", {"n": 1})
log.flush()
resource.setrlimit(resource.RLIMIT_FSIZE, (1000, 1000))
for n in range(2, 40):
    log.append("decision", {"n": n})
try:
    log.close()
except AuditWriteError:
    print("failed")
"""


@pytest.mark.slow
def test_a_write_that_stops_halfway_in_one_process_leaves_the_log_to_the_others(
    tmp_path: Path,
) -> None:
    """The limit cuts the write in the middle of a line, as a disk that fills up does."""
    log = opened(tmp_path)
    done = subprocess.run(
        [sys.executable, "-c", _LIMITED, str(tmp_path)], capture_output=True, text=True, check=False
    )
    assert done.stdout == "failed\n", done.stderr
    result = verify_dir(tmp_path, KEY)
    assert result.ok
    assert not result.torn_tail
    write(log, 100)
    found = numbers(tmp_path)
    assert found == [*range(1, len(found)), 100]
    assert len(found) > 2
    assert verify_dir(tmp_path, KEY).ok


def test_records_of_a_killed_process_are_on_disk_before_a_segment_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The killed process wrote them and never got to its fsync."""
    log = opened(tmp_path, segment_bytes=500)
    write(log, 1)
    head = read_tail(tmp_path, 1)[0]
    more = seal(1, head.ts_ms, AuditKind.DECISION, {"n": 2}, head.hash, "1-killed")
    intent = Intent(Head(head.seq, head.hash), Head(more.seq, more.hash))
    write_intent(tmp_path / LOCK_FILE, KEY, intent)
    append(tmp_path, more)
    order: list[str] = []
    real = os.fsync

    def spy(fd: int) -> None:
        order.append(os.path.basename(os.readlink(f"/proc/self/fd/{fd}")))
        real(fd)

    monkeypatch.setattr(writer.os, "fsync", spy)
    write(log, 3)
    assert len(list_segments(tmp_path)) == 2
    assert order[:3] == [segment_name(0), tmp_path.name, segment_name(1)]
    assert numbers(tmp_path) == [1, 2, 3]


def test_a_long_batch_shows_the_waiting_processes_that_it_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = opened(tmp_path, segment_bytes=500)
    marks: list[bytes] = []
    real = os.fsync

    def spy(fd: int) -> None:
        marks.append((tmp_path / LOCK_FILE).read_bytes())
        real(fd)

    monkeypatch.setattr(writer.os, "fsync", spy)
    write(log, *range(10))
    assert len(set(marks)) >= 5


# ---- reading -------------------------------------------------------------------------


def test_reading_creates_nothing_and_needs_no_write_access(tmp_path: Path) -> None:
    log = opened(tmp_path)
    write(log, 1)
    log.close()
    (tmp_path / LOCK_FILE).unlink()  # a log of an older version
    before = sorted(tmp_path.iterdir())
    for _ in range(2):
        tmp_path.chmod(0o500)
        try:
            assert verify_dir(tmp_path, KEY).ok
            assert len(read_tail(tmp_path, 5)) == 1
        finally:
            tmp_path.chmod(0o700)
        check_recovery(tmp_path, KEY)
        assert sorted(tmp_path.iterdir()) == before
        if not (tmp_path / LOCK_FILE).exists():
            opened(tmp_path).close()
        (tmp_path / LOCK_FILE).chmod(0o400)  # reading the lock file is enough
        before = sorted(tmp_path.iterdir())


@pytest.mark.parametrize("segment_bytes", [400, 100_000], ids=["pruned", "grown"])
def test_verifying_reads_the_log_as_it_was_when_it_began(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, segment_bytes: int
) -> None:
    log = opened(tmp_path, segment_bytes, 2)
    write(log, *range(6))
    newest = read_tail(tmp_path, 1)[0]
    real = writer._verify

    def meanwhile(*args: object) -> object:
        for number in range(6, 40):
            write(log, number)
        return real(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(writer, "_verify", meanwhile)
    result = verify_dir(tmp_path, KEY)
    assert result.ok, result
    assert result.head == Head(newest.seq, newest.hash)
    assert (read_records(tmp_path)[0].seq > newest.seq) == (segment_bytes == 400)


def test_the_anchor_is_read_while_nobody_can_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read later, it could name a record behind what the reader sees of the log."""
    write(opened(tmp_path), 1)
    real = writer.read_anchor

    def checked(directory: Path, key: bytes) -> Head | None:
        with pytest.raises(LockTimeoutError), file_lock(directory / LOCK_FILE, 0.02):
            pass
        return real(directory, key)

    monkeypatch.setattr(writer, "read_anchor", checked)
    assert verify_dir(tmp_path, KEY).anchored


def test_a_writer_pauses_between_batches_whatever_the_config_says(tmp_path: Path) -> None:
    log = AuditLog(tmp_path, AuditConfig(fsync_interval_ms=0), ManualClock())
    pauses: list[float] = []

    class Stop(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            pauses.append(timeout or 0.0)
            return super().wait(timeout)

    log._stop = Stop()
    log.append("decision", {"n": 1})
    until(lambda: pauses)
    log.close()
    assert min(pauses) >= 0.01


# ---- changes to the log while gateways run -------------------------------------------


def cut_newest(directory: Path, count: int) -> None:
    path = list_segments(directory)[-1]
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(lines[: len(lines) - count]))


@pytest.mark.parametrize("cut", [1, 2, 3])
def test_records_removed_while_gateways_run_are_missed(tmp_path: Path, cut: int) -> None:
    """The gateway that writes next does not follow the shortened log, whether or not
    the records removed were its own."""
    one, two = opened(tmp_path), opened(tmp_path)
    write(one, 1, 2)
    write(two, 3, 4)
    cut_newest(tmp_path, cut)
    write(one, 5)
    write(two, 6)
    result = verify_dir(tmp_path, KEY)
    assert (result.ok, result.reason) == (False, BROKEN)


def test_removed_records_of_a_gateway_that_has_ended_are_missed(tmp_path: Path) -> None:
    """Only ``head.json`` still names them: the gateway that runs never wrote them."""
    one, two = opened(tmp_path), opened(tmp_path)
    write(one, 1)
    write(two, 2, 3)
    two.close()
    cut_newest(tmp_path, 1)
    write(one, 4)
    result = verify_dir(tmp_path, KEY)
    assert (result.ok, result.reason) == (False, BROKEN)


def test_a_log_deleted_or_changed_while_a_gateway_runs_is_missed(tmp_path: Path) -> None:
    log = opened(tmp_path)
    write(log, 1, 2)
    list_segments(tmp_path)[0].unlink()
    write(log, 3)
    assert verify_dir(tmp_path, KEY).reason == "earliest record is not anchored"

    path = list_segments(tmp_path)[0]
    path.write_bytes(path.read_bytes() + b"not a record\n")
    write(log, 4)
    assert verify_dir(tmp_path, KEY).reason == "not a record"


# ---- logs that an older version broke ------------------------------------------------


class OldWriter:
    """A gateway before ADR 0082: it follows its own last record, whatever others wrote."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        last = read_tail(directory, 1)
        self.head = Head(-1, GENESIS) if not last else Head(last[0].seq, last[0].hash)

    def write(self, *batch: int) -> None:
        for number in batch:
            record = seal(
                self.head.seq + 1, 1000 + number, AuditKind.DECISION, {"n": number}, self.head.hash
            )
            self.head = Head(record.seq, record.hash)
            append(self.directory, record)
        write_anchor(self.directory, KEY, self.head)


def append(directory: Path, record: AuditRecord) -> None:
    directory.mkdir(exist_ok=True)
    with (directory / segment_name(0)).open("ab") as handle:
        handle.write(record.to_line().encode() + b"\n")


def older_log(directory: Path) -> None:
    one = OldWriter(directory)
    one.write(1, 2, 3)
    two = OldWriter(directory)
    one.write(4, 5)
    two.write(6)
    one.write(7)
    two.write(8, 9)


def test_a_log_of_an_older_version_verifies_and_goes_on(tmp_path: Path) -> None:
    OldWriter(tmp_path).write(1, 2, 3)
    assert verify_dir(tmp_path, KEY).ok
    assert [r.writer for r in read_records(tmp_path)] == [None] * 3
    write(opened(tmp_path), 4)
    assert verify_dir(tmp_path, KEY).ok
    assert "writer" not in json.loads(list_segments(tmp_path)[0].read_bytes().splitlines()[0])


@pytest.mark.parametrize("empty", [False, True])
def test_two_older_gateways_at_once_are_named_and_still_fail(tmp_path: Path, empty: bool) -> None:
    if empty:
        one, two = OldWriter(tmp_path), OldWriter(tmp_path)
        one.write(1, 2)
        two.write(3)
    else:
        older_log(tmp_path)
    for _ in range(2):
        result = verify_dir(tmp_path, KEY)
        assert not result.ok
        assert "2 chains" in str(result.reason)
        assert "older version" in str(result.reason)
        assert "cannot prove" in str(result.reason)
        write(opened(tmp_path), 10)  # the new version goes on behind the newest record


type Change = Callable[[list[AuditRecord]], list[AuditRecord]]


def _edit(records: list[AuditRecord]) -> list[AuditRecord]:
    changed = AuditRecord(
        records[4].seq, 1, records[4].kind, {"n": 99}, records[4].prev_hash, records[4].hash
    )
    return [*records[:4], changed, *records[5:]]


def _reseal(records: list[AuditRecord]) -> list[AuditRecord]:
    """As ``_edit``, with a hash that fits; the record after it then follows nothing."""
    old = records[3]
    return [*records[:3], seal(old.seq, 1, old.kind, {"n": 99}, old.prev_hash), *records[4:]]


def _named(records: list[AuditRecord]) -> list[AuditRecord]:
    """A second chain of records that all name a writer: this version leaves none."""
    out = [seal(0, 1, AuditKind.DECISION, {"n": 0}, GENESIS, "1-a")]
    for writer_name in ("1-a", "2-b"):
        out.append(seal(1, 1, AuditKind.DECISION, {"n": 1}, out[0].hash, writer_name))
    return out


@pytest.mark.parametrize(
    "change",
    [
        _edit,
        _reseal,
        _named,
        lambda r: r[1:],
        lambda r: [*r[:4], *r[5:]],
        lambda r: [*r, r[4]],
        lambda r: [r[1], r[0], *r[2:]],
        lambda r: r[:-1],
    ],
    ids=["edited", "resealed", "named", "oldest", "middle", "twice", "order", "anchored"],
)
def test_a_change_to_such_a_log_is_never_explained(tmp_path: Path, change: Change) -> None:
    older_log(tmp_path)
    records = change(read_records(tmp_path))
    list_segments(tmp_path)[0].unlink()
    for record in records:
        append(tmp_path, record)
    if change is _named:
        write_anchor(tmp_path, KEY, Head(records[-1].seq, records[-1].hash))
    result = verify_dir(tmp_path, KEY)
    assert not result.ok
    assert "older version" not in str(result.reason)


def _by_two_gateways(directory: Path) -> None:
    one, two = opened(directory), opened(directory)
    write(one, 1, 2)
    write(two, 3, 4)
    write(one, 5, 6)


@pytest.mark.e2e
@pytest.mark.parametrize(
    ("make", "whole"),
    [(_by_two_gateways, "ok: 6 records verify"), (older_log, "2 chains")],
    ids=["this version", "older version"],
)
def test_the_command_reads_a_log_of_several_gateways(
    tmp_path: Path, make: Callable[[Path], None], whole: str
) -> None:
    config, state = tmp_path / "gateway.yaml", tmp_path / "state"
    config.write_text(json.dumps({"state_dir": str(state), "servers": []}))
    state.mkdir(mode=0o700)
    (state / "server.key").write_bytes(b"s" * 32)  # the key behind KEY
    (state / "server.key").chmod(0o600)

    def verify() -> tuple[int, str]:
        argv = [sys.executable, "-m", "provgate.cli", "--config", str(config), "audit", "verify"]
        done = subprocess.run(argv, capture_output=True, text=True, check=False, timeout=120)
        return done.returncode, done.stdout + done.stderr

    make(state / "audit")
    code, said = verify()
    assert whole in said
    assert code == (0 if make is _by_two_gateways else 1), said

    [segment] = list_segments(state / "audit")
    records = _edit(read_records(state / "audit"))
    segment.write_text("".join(record.to_line() + "\n" for record in records))
    code, said = verify()
    assert code == 1, said
    assert "fail: chain breaks at record index 4" in said
    assert "older version" not in said


@pytest.mark.slow
def test_a_slow_holder_that_goes_on_is_waited_for(tmp_path: Path) -> None:
    path = tmp_path / LOCK_FILE
    code = (
        "import sys,time;from pathlib import Path;from provgate.storage import file_lock\n"
        "with file_lock(Path(sys.argv[1])) as alive:\n print('held', flush=True)\n"
        " for _ in range(30): time.sleep(0.1); alive()\n"
    )
    argv = [sys.executable, "-c", code, str(path)]
    with subprocess.Popen(argv, stdout=subprocess.PIPE, text=True) as slow:
        assert slow.stdout is not None
        assert slow.stdout.readline() == "held\n"
        with file_lock(path, 1.5):
            assert slow.wait(30) == 0


@pytest.mark.slow
def test_waiting_behind_many_short_holders_is_no_error(tmp_path: Path) -> None:
    path = tmp_path / LOCK_FILE
    code = (
        "import sys,time;from pathlib import Path;from provgate.storage import file_lock\n"
        "while True:\n with file_lock(Path(sys.argv[1])): time.sleep(0.1)\n"
    )
    busy = [subprocess.Popen([sys.executable, "-c", code, str(path)]) for _ in range(3)]
    try:
        until(path.exists)
        for _ in range(3):
            with file_lock(path, 5.0):
                pass
    finally:
        for process in busy:
            process.kill()
            process.wait()
