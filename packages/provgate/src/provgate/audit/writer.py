"""The audit log writer: JSON Lines segments, rotation, pruning and verification.

Responsibility: implement :class:`provgate.ports.AuditSink`. ``append``
checks the body, gives the record its sequence number and timestamp under a
lock and queues it; it does no serialisation or hashing (ADR 0062). A
background thread takes queued records in order, serialises them, extends the
hash chain, writes them in batches and fsyncs at most once per
``fsync_interval_ms``, so a crash loses at most that window: a record queued but
not yet hashed is lost whole, never written in part. Writes only ever
append whole lines, and recovery drops a torn final line, so a crash never
leaves an invalid chain prefix. Segments rotate at ``segment_bytes`` (checked
after each batch). When rotation leaves more than ``keep_segments`` segments,
or the oldest closed segments are older than ``keep_days``, they are deleted
after a checkpoint record carrying the head hash of the pruned prefix is
written and fsynced at the end of the segment being closed, so verification of
the remaining log still anchors. Bodies may hold only strings, integers,
booleans, null, lists and objects: a browser re-verifies the chain with its own
canonical JSON, and floats do not serialise identically everywhere. With an
anchor key, every flush also rewrites ``head.json`` (see
:mod:`provgate.audit.anchor`) after the records it names are fsynced, so
verification can detect a rewritten log or deleted newest records. The
in-memory head moves only after the records it names are fsynced. If writing
fails (a full disk, an I/O error, a record that cannot be serialised), the log
is failed for good: every later ``append`` raises ``AuditWriteError``, and so
do ``flush``, ``head``, ``rotate`` and ``close``, so the gateway, which records
each decision before it forwards the call, forwards nothing more (ADR 0062).
This module must not decide what is recorded or format untrusted data into
text.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import re
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, cast

from mcp_relay.types import JsonObject, JsonValue

from provgate.audit.anchor import AnchorError, Head, read_anchor, write_anchor
from provgate.audit.record import GENESIS, AuditKind, AuditRecord, chain_hash, seal
from provgate.config import AuditConfig
from provgate.ports import Clock

_LOG = logging.getLogger(__name__)

GENESIS_HEAD = Head(-1, GENESIS)
"""The anchor of a keyed log before its opening record is written."""
SEGMENT_RE = re.compile(r"^audit-(\d{8})\.jsonl$")
FILE_MODE = 0o600
DIR_MODE = 0o700
MAX_QUEUE = 65536
"""Queued records above which ``append`` flushes synchronously (back-pressure)."""
_CHUNK = 65536
_MS_PER_DAY = 86_400_000
MAX_DEPTH = 256
"""Deepest nesting of lists and objects a body may have; ``json`` recurses per level."""
_MAX_INT_BITS = int((sys.get_int_max_str_digits() or 4300) * 3.32) - 64
"""Integers wider than this may have more decimal digits than ``int`` will print."""


class AuditBodyError(ValueError):
    """A body holds a float or a non-string key, or the record kind is unknown."""


class AuditClosedError(RuntimeError):
    """``append`` was called after ``close`` or ``kill``."""


class AuditCorruptError(RuntimeError):
    """Recovery found a complete line that is not a valid record."""


class AuditWriteError(RuntimeError):
    """Writing the log failed; it takes no more records. The message is fixed text."""


_SCALARS: frozenset[type] = frozenset({str, int, bool, type(None)})


def check_body(value: JsonValue) -> None:
    """Raise AuditBodyError unless ``value`` holds only str, int, bool, None, list,
    dict, and canonical serialisation on the writer thread cannot fail on it.

    Strings and keys must encode as UTF-8 (no lone surrogates), integers must
    print in decimal, and nesting is at most ``MAX_DEPTH`` deep. Runs on the
    request path, so it walks with a stack and tests exact types; only
    subclasses (string enums) take the slower ``isinstance`` test, and only
    non-ASCII text is encoded.
    """
    stack: list[tuple[JsonValue, int]] = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        kind = type(item)
        if kind is str:
            _check_text(cast(str, item))
        elif kind is int:
            _check_int(cast(int, item))
        elif kind in _SCALARS:
            continue
        elif depth >= MAX_DEPTH and isinstance(item, dict | list):
            raise AuditBodyError("audit body nested too deeply")
        elif isinstance(item, dict):
            for key in item:
                if not (type(key) is str or isinstance(key, str)):
                    raise AuditBodyError("non-string key")
                _check_text(key)
            stack.extend((child, depth + 1) for child in item.values())
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item)
        elif isinstance(item, str):
            _check_text(item)
        elif isinstance(item, int):
            _check_int(item)
        else:
            raise AuditBodyError(f"audit bodies may not hold {kind.__name__}")


def _check_text(text: str) -> None:
    if text.isascii():
        return
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise AuditBodyError("audit body text is not valid Unicode") from None


def _check_int(number: int) -> None:
    if number.bit_length() > _MAX_INT_BITS:
        raise AuditBodyError("audit body integer too large")


def segment_name(index: int) -> str:
    return f"audit-{index:08d}.jsonl"


def list_segments(directory: Path) -> list[Path]:
    """Segment files in chain order."""
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if SEGMENT_RE.match(p.name))


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _last_newline(handle: BinaryIO, size: int) -> int:
    """Offset of the last ``\\n`` in the file, or -1."""
    end = size
    while end > 0:
        start = max(0, end - _CHUNK)
        handle.seek(start)
        found = handle.read(end - start).rfind(b"\n")
        if found >= 0:
            return start + found
        end = start
    return -1


def _last_line(path: Path) -> bytes | None:
    """The last complete line of a file (without its newline), or None."""
    with path.open("rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        end = _last_newline(handle, size)
        if end < 0:
            return None
        start = _last_newline(handle, end) + 1
        handle.seek(start)
        return handle.read(end - start)


def _drop_torn_tail(path: Path) -> None:
    """Truncate bytes after the last newline: the remains of an interrupted write."""
    with path.open("r+b") as handle:
        size = os.fstat(handle.fileno()).st_size
        keep = _last_newline(handle, size) + 1
        if keep != size:
            handle.truncate(keep)
            handle.flush()
            os.fsync(handle.fileno())


def _parse(line: bytes) -> AuditRecord:
    data = json.loads(line)
    if not isinstance(data, dict):
        raise ValueError("record is not an object")
    return AuditRecord.from_json(data)


@dataclass(slots=True)
class _Segment:
    path: Path
    index: int
    size: int
    last_hash: str | None
    last_seq: int | None
    last_ts_ms: int | None

    @staticmethod
    def load(path: Path) -> _Segment:
        match = SEGMENT_RE.match(path.name)
        if match is None:  # pragma: no cover - list_segments filters names
            raise AuditCorruptError(path.name)
        line = _last_line(path)
        record = None
        if line is not None:
            try:
                record = _parse(line)
            except (ValueError, KeyError, TypeError) as exc:
                raise AuditCorruptError(f"{path.name}: last line is not a record") from exc
        return _Segment(
            path=path,
            index=int(match.group(1)),
            size=path.stat().st_size,
            last_hash=None if record is None else record.hash,
            last_seq=None if record is None else record.seq,
            last_ts_ms=None if record is None else record.ts_ms,
        )


@dataclass(frozen=True, slots=True)
class _Pending:
    """A record as ``append`` queues it: numbered and timed, not yet serialised or hashed.

    The body belongs to the log from ``append`` on; callers must not change it.
    """

    seq: int
    ts_ms: int
    kind: AuditKind
    body: JsonObject


@dataclass(frozen=True, slots=True)
class _Queued:
    line: bytes
    hash: str
    seq: int
    ts_ms: int


class AuditLog:
    """Append-only, hash-chained audit log in ``directory``.

    Bounds: at most ``MAX_QUEUE`` queued records in memory (``append`` then flushes
    synchronously); one open segment file; segment metadata for at most
    ``keep_segments`` plus one segments on disk.
    """

    def __init__(
        self,
        directory: Path,
        config: AuditConfig,
        clock: Clock,
        anchor_key: bytes | None = None,
    ) -> None:
        """``anchor_key`` (from :func:`provgate.audit.anchor.anchor_key`) turns on
        the keyed head anchor; production wiring always passes it."""
        self._dir = directory
        self._anchor_key = anchor_key
        self._config = config
        self._clock = clock
        self._keep = max(2, config.keep_segments)
        directory.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
        self._chain_lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._wake = threading.Condition(self._chain_lock)
        self._queue: list[_Pending] = []
        self._segments = self._recover()
        tail = next((s for s in reversed(self._segments) if s.last_hash is not None), None)
        self._head = GENESIS if tail is None else str(tail.last_hash)
        self._seq = 0 if tail is None or tail.last_seq is None else tail.last_seq + 1
        if anchor_key is not None and tail is None and read_anchor(directory, anchor_key) is None:
            # An empty keyed log starts anchored at GENESIS: a writer killed before
            # its opening flush is anchored still verifies, and a missing
            # head.json then always means it was removed.
            write_anchor(directory, anchor_key, GENESIS_HEAD)
        self._file: BinaryIO | None = None
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._closed = False
        self._failed = False
        self._stop = threading.Event()

    # ---- recovery ----------------------------------------------------------------

    def _recover(self) -> list[_Segment]:
        paths = list_segments(self._dir)
        if not paths:
            return [self._empty_segment(0)]
        _drop_torn_tail(paths[-1])
        return [_Segment.load(p) for p in paths]

    def _empty_segment(self, index: int) -> _Segment:
        return _Segment(self._dir / segment_name(index), index, 0, None, None, None)

    # ---- AuditSink ---------------------------------------------------------------

    @property
    def head(self) -> str:
        """Hash of the newest record, after writing everything queued. Raises
        AuditWriteError once writing has failed."""
        with self._io_lock:
            self._flush_locked()
            return self._head

    @property
    def failed(self) -> bool:
        """Writing failed; the log takes no more records."""
        return self._failed

    def append(self, kind: str, body: JsonObject) -> None:
        """Number, time and queue the record; the writer thread hashes it in order."""
        try:
            record_kind = AuditKind(kind)
        except ValueError as exc:
            raise AuditBodyError(f"unknown record kind {kind}") from exc
        check_body(body)
        with self._chain_lock:
            if self._failed:
                raise AuditWriteError("audit log write failed")
            if self._closed:
                raise AuditClosedError("audit log is closed")
            self._queue.append(self._pending_locked(record_kind, body))
            backlog = len(self._queue)
            self._wake.notify()
        self._ensure_thread()
        if backlog >= MAX_QUEUE:
            self.flush()

    def _pending_locked(self, kind: AuditKind, body: JsonObject) -> _Pending:
        pending = _Pending(self._seq, int(self._clock.now() * 1000), kind, body)
        self._seq += 1
        return pending

    def _seal_all(self, batch: list[_Pending]) -> list[_Queued]:
        """Serialise ``batch`` and chain it from the head, without moving the head:
        that happens only when the records are fsynced. Only under the io lock."""
        out: list[_Queued] = []
        head = self._head
        for pending in batch:
            record = seal(pending.seq, pending.ts_ms, pending.kind, pending.body, head)
            head = record.hash
            line = record.to_line().encode("utf-8") + b"\n"
            out.append(_Queued(line, record.hash, record.seq, record.ts_ms))
        return out

    # ---- writing -----------------------------------------------------------------

    def flush(self) -> None:
        """Write and fsync every queued record; rotate if the segment is full.
        Raises AuditWriteError once writing has failed."""
        with self._io_lock:
            self._flush_locked()

    def rotate(self) -> None:
        """Flush, then close the current segment (if it holds records) and prune."""
        with self._io_lock:
            self._flush_locked()
            with self._failing():
                if self._segments[-1].size > 0:
                    self._roll()
                self._prune()

    def close(self) -> None:
        """Stop the writer thread after it writes and fsyncs everything queued.
        Raises AuditWriteError, after closing, if writing has failed."""
        with self._chain_lock:
            self._closed = True
            self._stopping = True
            self._wake.notify()
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        with self._io_lock, self._failing():
            try:
                self._flush_locked()
            finally:
                self._close_file()  # may write what a failed write left in its buffer

    def kill(self) -> None:
        """Stop without writing queued records, as a crash would (tests and soak only)."""
        with self._chain_lock:
            self._closed = True
            self._stopping = True
            self._queue.clear()
            self._wake.notify()
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        with self._io_lock:
            self._close_file()

    def tail(self, n: int) -> list[AuditRecord]:
        """The last ``n`` records on disk, after flushing."""
        self.flush()
        return read_tail(self._dir, n)

    def _ensure_thread(self) -> None:
        if self._thread is not None:
            return
        with self._chain_lock:
            if self._thread is None and not self._stopping:
                self._thread = threading.Thread(
                    target=self._run, name="provgate-audit", daemon=True
                )
                self._thread.start()

    def _run(self) -> None:
        """Write a batch as soon as one is queued, then wait out the fsync interval."""
        interval = max(0, self._config.fsync_interval_ms) / 1000
        while True:
            with self._chain_lock:
                while not self._queue and not self._stopping:
                    self._wake.wait()
                if self._stopping:
                    return
            try:
                self.flush()
            except AuditWriteError as exc:
                _LOG.error("audit writer thread stopped, log failed: %s", _cause(exc))
                return  # the log is failed; appends and flushes raise from now on
            self._stop.wait(interval)

    def _drain(self) -> list[_Pending]:
        with self._chain_lock:
            batch, self._queue = self._queue, []
        return batch

    def _flush_locked(self) -> None:
        """Write the queue, then prune. An empty flush changes nothing on disk."""
        if self._failed:
            raise AuditWriteError("audit log write failed")
        batch = self._drain()
        if not batch:
            return
        with self._failing():
            self._write(self._seal_all(batch))
            self._anchor()
            self._prune()

    @contextmanager
    def _failing(self) -> Iterator[None]:
        """Turn any error while writing into a failed log and AuditWriteError.

        The records of the batch being written may be partly on disk; the head
        names the last fsynced one. Queued records are dropped: none of them
        can follow a record that may be missing.
        """
        try:
            yield
        except BaseException as exc:
            with self._chain_lock:
                self._failed = True
                self._queue.clear()
            if not isinstance(exc, Exception):
                raise  # KeyboardInterrupt, SystemExit: the log is failed, the exit goes on
            raise AuditWriteError("audit log write failed") from exc

    def _anchor(self) -> None:
        """Name the newest fsynced record in ``head.json``, when keyed.

        Written after each batch and, when pruning, after the checkpoint is on
        disk and before any segment is deleted, so a crash cannot leave an
        anchor that names a deleted record.
        """
        if self._anchor_key is None:
            return
        tail = next((s for s in reversed(self._segments) if s.last_hash is not None), None)
        if tail is not None and tail.last_seq is not None and tail.last_hash is not None:
            write_anchor(self._dir, self._anchor_key, Head(tail.last_seq, tail.last_hash))

    def _open(self) -> BinaryIO:
        if self._file is None:
            fd = os.open(self._segments[-1].path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, FILE_MODE)
            self._file = os.fdopen(fd, "ab")
        return self._file

    def _close_file(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def _write(self, batch: list[_Queued]) -> None:
        """Append ``batch``, rolling to a new segment before a line would overflow one."""
        chunk: list[_Queued] = []
        size = self._segments[-1].size
        for queued in batch:
            if size > 0 and size + len(queued.line) > self._config.segment_bytes:
                self._write_chunk(chunk)
                self._roll()
                chunk, size = [], 0
            chunk.append(queued)
            size += len(queued.line)
        self._write_chunk(chunk)

    def _write_chunk(self, chunk: list[_Queued]) -> None:
        if not chunk:
            return
        handle = self._open()
        data = b"".join(q.line for q in chunk)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
        segment, last = self._segments[-1], chunk[-1]
        segment.size += len(data)
        segment.last_hash, segment.last_seq, segment.last_ts_ms = last.hash, last.seq, last.ts_ms
        self._head = last.hash

    # ---- rotation and pruning ------------------------------------------------------

    def _roll(self) -> None:
        """Close the current segment and open the next one."""
        current = self._segments[-1]
        self._close_file()
        self._segments.append(self._empty_segment(current.index + 1))
        self._open()
        _fsync_dir(self._dir)

    def _prune(self) -> bool:
        """Prune until nothing is prunable.

        A checkpoint also writes records appended meanwhile, which may roll
        further segments, so one pass can leave more than ``keep_segments``.
        Each pass with nothing appended leaves at most ``keep_segments``.
        True when anything was pruned.
        """
        pruned = False
        while self._prune_once():
            pruned = True
        return pruned

    def _prune_once(self) -> bool:
        """Delete the oldest closed segments after a checkpoint that anchors the rest.

        The checkpoint is the last record of the current segment, which is then
        closed, so it never sits in the open segment that a crash could tear.
        """
        pruned = self._prunable()
        if not pruned:
            return False
        self._write_checkpoint(pruned)
        self._roll()
        self._anchor()
        for segment in pruned:
            segment.path.unlink(missing_ok=True)
        self._segments = self._segments[len(pruned) :]
        _fsync_dir(self._dir)
        return True

    def _prunable(self) -> list[_Segment]:
        """The oldest closed segments beyond ``keep_segments`` or older than ``keep_days``."""
        closed = self._segments[:-1]
        excess = len(self._segments) + 1 - self._keep if len(self._segments) > self._keep else 0
        cutoff = int(self._clock.now() * 1000) - self._config.keep_days * _MS_PER_DAY
        old = 0
        for segment in closed:
            if segment.last_ts_ms is None or segment.last_ts_ms >= cutoff:
                break
            old += 1
        return closed[: min(len(closed), max(excess, old))]

    def _write_checkpoint(self, pruned: list[_Segment]) -> None:
        anchored = [s for s in pruned if s.last_hash is not None]
        body: JsonObject = {
            "head_hash": anchored[-1].last_hash if anchored else None,
            "head_seq": anchored[-1].last_seq if anchored else None,
            "pruned": [s.path.name for s in pruned],
        }
        with self._chain_lock:
            batch, self._queue = self._queue, []
            batch.append(self._pending_locked(AuditKind.CHECKPOINT, body))
        self._write(self._seal_all(batch))


# ---- reading and verification ----------------------------------------------------------


def check_recovery(directory: Path, key: bytes | None) -> None:
    """Raise what :class:`AuditLog` would raise on opening ``directory``, without writing.

    Raises AuditCorruptError when the last line of a segment is not a record,
    AnchorError for a bad anchor of an empty log, and OSError.
    """
    paths = list_segments(directory)
    if paths:
        with paths[-1].open("r+b"):
            pass  # opening truncates a torn line, so the file must be writable
    segments = [_Segment.load(p) for p in paths]
    if key is not None and all(s.last_hash is None for s in segments):
        read_anchor(directory, key)


@dataclass(frozen=True, slots=True)
class VerifyResult:
    """Outcome of :func:`verify_dir`. ``bad_*`` locate the earliest bad record."""

    ok: bool
    records_checked: int
    segments: int
    anchor: str | None
    """``prev_hash`` of the earliest record: GENESIS, or a checkpoint's head hash."""
    torn_tail: bool
    """The last segment ended in an incomplete line (an interrupted write); ignored."""
    bad_file: str | None = None
    bad_line: int | None = None
    """1-based line number within ``bad_file``."""
    bad_index: int | None = None
    """0-based index of the bad record across the whole log."""
    reason: str | None = None
    head: Head | None = None
    """The newest complete record, for the operator to keep outside this host."""
    anchored: bool = False
    """A keyed ``head.json`` was checked and its record is in the log."""


@dataclass(frozen=True, slots=True)
class _Line:
    file: str
    number: int
    raw: bytes


def _lines(segments: list[Path]) -> Iterator[_Line | str]:
    """Every complete line; yields a reason string for an incomplete line in a closed segment."""
    for position, path in enumerate(segments):
        parts = path.read_bytes().split(b"\n")
        fragment = parts.pop()
        for number, raw in enumerate(parts, start=1):
            yield _Line(path.name, number, raw)
        if fragment:
            yield "torn" if position == len(segments) - 1 else f"{path.name}:incomplete"


@dataclass(slots=True)
class _Verifier:
    segments: int
    checked: int = 0
    prev: str | None = None
    anchor: str | None = None
    torn: bool = False
    earliest: _Line | None = None
    head: Head | None = None
    wanted: dict[int, str] = field(default_factory=dict)
    found: dict[int, str] = field(default_factory=dict)

    def bad(self, line: _Line, reason: str) -> VerifyResult:
        return VerifyResult(
            False, self.checked, self.segments, self.anchor, self.torn,
            line.file, line.number, self.checked, reason,
        )  # fmt: skip

    def check(self, line: _Line, checkpoints: set[str]) -> str | None:
        try:
            record = _parse(line.raw)
        except (ValueError, KeyError, TypeError):
            return "not a record"
        if self.prev is None:
            self.anchor = self.prev = record.prev_hash
            self.earliest = line
        if record.prev_hash != self.prev or chain_hash(record.unsealed(), self.prev) != record.hash:
            return "hash chain broken"
        head = record.body.get("head_hash")
        if record.kind == AuditKind.CHECKPOINT and isinstance(head, str):
            checkpoints.add(head)
        self.prev = record.hash
        self.checked += 1
        self.head = Head(record.seq, record.hash)
        if record.seq in self.wanted:
            self.found[record.seq] = record.hash
        return None

    def missing(self, head: Head) -> bool:
        if head == GENESIS_HEAD:
            return False
        return self.found.get(head.seq) != head.hash

    def fail(self, reason: str) -> VerifyResult:
        return VerifyResult(
            False, self.checked, self.segments, self.anchor, self.torn,
            reason=reason, head=self.head,
        )  # fmt: skip


def verify_dir(
    directory: Path, key: bytes | None = None, expected: Head | None = None
) -> VerifyResult:
    """Verify every segment in ``directory`` as one hash chain.

    The earliest record must chain from GENESIS or from the head hash named by
    a checkpoint record in the log. A torn final line in the last segment is
    the remains of a crash and is ignored. With ``key`` (the anchor key), a
    log holding records must have a ``head.json`` whose MAC verifies and whose
    record is in the chain. With ``expected`` (a head the operator recorded
    elsewhere), that record must be in the chain too.
    """
    segments = list_segments(directory)
    state = _Verifier(len(segments))
    try:
        anchored = None if key is None else read_anchor(directory, key)
    except AnchorError as exc:
        return state.fail(str(exc))
    for head in (anchored, expected):
        if head is not None:
            state.wanted[head.seq] = head.hash
    checkpoints: set[str] = set()
    for item in _lines(segments):
        if isinstance(item, str):
            if item == "torn":
                state.torn = True
                continue
            name = item.split(":", 1)[0]
            return state.bad(_Line(name, 0, b""), "incomplete line in a closed segment")
        reason = state.check(item, checkpoints)
        if reason is not None:
            return state.bad(item, reason)
    if state.earliest is not None and state.anchor not in (GENESIS, *checkpoints):
        return VerifyResult(
            False, 0, len(segments), state.anchor, state.torn,
            state.earliest.file, state.earliest.number, 0, "earliest record is not anchored",
        )  # fmt: skip
    return _check_heads(state, key, anchored, expected)


def _check_heads(
    state: _Verifier, key: bytes | None, anchored: Head | None, expected: Head | None
) -> VerifyResult:
    if key is not None and anchored is None and state.checked > 0:
        return state.fail("head anchor missing")
    if anchored is not None and state.missing(anchored):
        return state.fail("head anchor names a record not in the log")
    if expected is not None and state.missing(expected):
        return state.fail("expected head not in the log")
    return VerifyResult(
        True, state.checked, state.segments, state.anchor, state.torn,
        head=state.head, anchored=anchored is not None,
    )  # fmt: skip


def read_records(directory: Path) -> list[AuditRecord]:
    """Every complete record in chain order. Raises AuditCorruptError on a bad line."""
    out = []
    for item in _lines(list_segments(directory)):
        if isinstance(item, str):
            continue
        try:
            out.append(_parse(item.raw))
        except (ValueError, KeyError, TypeError) as exc:
            raise AuditCorruptError(f"{item.file}:{item.number}") from exc
    return out


def read_tail(directory: Path, n: int) -> list[AuditRecord]:
    """The last ``n`` complete records, reading segments from the newest backwards."""
    if n <= 0:
        return []
    collected: list[AuditRecord] = []
    for path in reversed(list_segments(directory)):
        lines = [ln for ln in path.read_bytes().split(b"\n")[:-1] if ln]
        records = [_parse(ln) for ln in lines[-(n - len(collected)) :]]
        collected = records + collected
        if len(collected) >= n:
            break
    return collected


def _cause(exc: AuditWriteError) -> str:
    """Why writing failed, for the log: the exception class, and for an OS error
    its errno name and message. No other message is logged, since one could
    quote a record."""
    cause = exc.__cause__
    if cause is None:
        return "an earlier write had failed"
    name = type(cause).__name__
    if isinstance(cause, OSError) and cause.errno is not None:
        return f"{name} {errno.errorcode.get(cause.errno, cause.errno)}: {cause.strerror}"
    return name
