"""Mode B context labels.

Responsibility: hold one label per client context (ADR 0008: the process for
stdio, the bearer token for HTTP), the join of every result returned in that
context, and answer what it is now. The label only rises (in the
``flows_to`` order) until ``reset`` clears that one context.

Bound and eviction fail closed (ADR 0050). At most ``max_contexts`` live
entries; an entry idle for longer than ``ttl_seconds`` (monotonic clock,
refreshed by every read and every result) or pushed out by the LRU bound
moves to a tombstone that keeps its label, so it never returns to BOTTOM by
waiting. Tombstones are bounded by ``max_tombstones``; the oldest one that
overflows is recorded in a fixed-size bit filter and its context then reads
as TOP. The filter has no false negatives, only false positives, which make an
unrelated new context start at TOP: that over-blocks and never under-blocks.
Only ``reset`` (an operator action) returns a context to BOTTOM, not a restart
either: ``observe`` raises the label at once, ``saved`` returns when the
``LabelLedger`` holds it, ``record`` does both, and the saved labels are loaded
at start (ADR 0079).
Three more bounds, all restricting: a label with too many or too long reader
names becomes TOP (``readerbound``); after
``MAX_WRITES`` writes for one context the ledger is given TOP, which covers every
later label, while the live label stays exact; and a context whose saved label
covers it writes nothing. Mode B is
coarse by design: the gateway cannot see which earlier result influenced
which argument of a label-unaware client, so it assumes all of them did. This
module must not decide policy.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from dataclasses import dataclass, replace

import anyio.to_thread

from provgate.gateway.ledger import LabelLedger, NoLedger
from provgate.gateway.readerbound import bounded
from provgate.labels import BOTTOM, TOP, Label
from provgate.ports import Clock

MAX_WRITES = 16
_FILTER_BITS = 1 << 16
_FILTER_HASHES = 3


@dataclass(slots=True)
class _Saved:
    """What the ledger holds for one context, and what it must hold. Shared by the
    event loop, which only sets ``wanted``, and the thread that writes."""

    label: Label = BOTTOM
    wanted: Label = BOTTOM
    writes: int = 0
    oversized_by: str | None = None
    """The server whose result made the label TOP by naming too many readers."""

    @property
    def current(self) -> bool:
        return self.wanted.flows_to(self.label)


@dataclass(frozen=True, slots=True)
class _Entry:
    label: Label
    seen: float
    saved: _Saved


class _LostFilter:
    """A fixed-size Bloom filter of context ids whose label was forgotten."""

    __slots__ = ("_bits",)

    def __init__(self) -> None:
        self._bits = bytearray(_FILTER_BITS // 8)

    def add(self, context_id: str) -> None:
        for bit in _positions(context_id):
            self._bits[bit >> 3] |= 1 << (bit & 7)

    def __contains__(self, context_id: str) -> bool:
        return all(self._bits[bit >> 3] & (1 << (bit & 7)) for bit in _positions(context_id))


def _positions(context_id: str) -> tuple[int, ...]:
    digest = hashlib.blake2b(context_id.encode(), digest_size=4 * _FILTER_HASHES).digest()
    return tuple(
        int.from_bytes(digest[4 * i : 4 * i + 4], "big") % _FILTER_BITS
        for i in range(_FILTER_HASHES)
    )


class ContextStore:
    __slots__ = (
        "_cleared",
        "_clock",
        "_entries",
        "_ledger",
        "_lost",
        "_max",
        "_max_tombs",
        "_resets",
        "_resetting",
        "_tombs",
        "_ttl",
        "_unknown",
        "_writing",
    )

    def __init__(
        self,
        max_contexts: int,
        ttl_seconds: float,
        clock: Clock,
        max_tombstones: int | None = None,
        ledger: LabelLedger | None = None,
    ) -> None:
        """``ledger`` None keeps labels for the life of the process only."""
        if max_contexts < 1:
            raise ValueError("max_contexts must be at least 1")
        self._max = max_contexts
        self._max_tombs = 4 * max_contexts if max_tombstones is None else max_tombstones
        self._ttl = ttl_seconds
        self._clock = clock
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._tombs: OrderedDict[str, _Entry] = OrderedDict()
        self._lost = _LostFilter()
        # Ids in the lost filter that an operator reset; bounded like tombstones.
        self._cleared: OrderedDict[str, None] = OrderedDict()
        self._ledger: LabelLedger = NoLedger() if ledger is None else ledger
        # Ids of the ledger only, so bounded by its entries.
        self._unknown: set[str] = set()
        self._writing = threading.Lock()
        self._resetting = threading.Lock()
        self._resets = 0
        for context_id, label in sorted(self._ledger.load().items()):
            self._enter(context_id, label)

    def __len__(self) -> int:
        return len(self._entries)

    def label(self, context_id: str) -> Label:
        """The context label now. BOTTOM only for a context never seen or reset
        since; a forgotten context reads as its last label or TOP."""
        entry = self._live(context_id) or self._revive(context_id)
        return entry.label

    async def record(self, context_id: str, label: Label, oversized_by: str | None = None) -> None:
        """Join ``label``, of a result that may be handed out when this returns. A reset
        in the meantime clears what the client had, not a result it gets after it, so
        the label is joined again."""
        while True:
            resets = self._resets
            self.observe(context_id, label, oversized_by)
            await self.saved(context_id)
            if self._resetting.locked():
                await anyio.to_thread.run_sync(self._reset_done)
            if resets == self._resets:
                return

    def _reset_done(self) -> None:
        with self._resetting:
            pass

    def observe(self, context_id: str, label: Label, oversized_by: str | None = None) -> Label:
        """Join ``label`` into the context and return the new context label. The
        caller must not hand out the result before ``saved`` returns. ``oversized_by``
        is the server whose result named too many readers, when that made it TOP."""
        entry = self._live(context_id) or self._revive(context_id)
        if oversized_by is not None and entry.label != TOP:
            entry.saved.oversized_by = oversized_by
        joined = bounded(entry.label.join(label))
        if label != BOTTOM:
            # From here on it is TOP for what it read, not for lack of a record.
            self._unknown.discard(context_id)
            entry.saved.wanted = joined
        self._entries[context_id] = _Entry(joined, self._clock.monotonic(), entry.saved)
        self._entries.move_to_end(context_id)
        self._trim()
        return joined

    async def saved(self, context_id: str) -> None:
        """Return when the ledger covers everything observed in ``context_id``; other
        calls go on meanwhile. Raises when it cannot be written."""
        entry = self._entries.get(context_id)
        if entry is not None and not entry.saved.current:
            await anyio.to_thread.run_sync(self._write, context_id, entry.saved)

    def flush(self, context_id: str) -> None:
        """As ``saved``, but blocks the caller."""
        entry = self._entries.get(context_id)
        if entry is not None:
            self._write(context_id, entry.saved)

    def _write(self, context_id: str, saved: _Saved) -> None:
        with self._writing:
            if saved.current:  # another call has written it while this one waited
                return
            label = TOP if saved.writes >= MAX_WRITES else saved.wanted
            self._ledger.save(context_id, label)
            saved.label = label
            saved.writes += 1

    def begin(self, prefix: str, new_id: str) -> None:
        """Start the session ``new_id`` of this process. Its client may be that of any
        session under ``prefix`` that did not end, so it starts with all their labels."""
        for context_id, label in self._ledger.claim(prefix, new_id).items():
            self._enter(context_id, label)

    def leave(self, context_id: str) -> None:
        """End the session ``context_id``. The labels that it started with stay for the
        next session, unless ``reset`` cleared them."""
        self._ledger.leave(context_id)

    def reset(self, context_id: str) -> bool:
        """Return exactly one context to BOTTOM. True when it held a label."""
        with self._resetting:
            existed = self._reset(context_id)
            self._resets += 1
        return existed

    def _reset(self, context_id: str) -> bool:
        with self._writing:
            existed = self._ledger.remove(context_id)
            for entry in (self._entries.get(context_id), self._tombs.get(context_id)):
                if entry is not None:
                    entry.saved.wanted = BOTTOM  # a write that still waits has nothing to do
            self._unknown.discard(context_id)
            existed = self._entries.pop(context_id, None) is not None or existed
            existed = self._tombs.pop(context_id, None) is not None or existed
        if context_id in self._lost:
            self._clear(context_id)
            existed = True
        return existed

    def unknown(self, context_id: str) -> bool:
        """The context is TOP because its record was missing or damaged at a start,
        and since then nobody reset it and it received nothing above BOTTOM."""
        return context_id in self._unknown

    def oversized_by(self, context_id: str) -> str | None:
        """The server whose result made the context TOP by naming too many readers. Not
        known any more after a restart."""
        entry = self._entries.get(context_id) or self._tombs.get(context_id)
        return None if entry is None else entry.saved.oversized_by

    def context_ids(self) -> list[str]:
        return sorted(self._entries)

    def _enter(self, context_id: str, label: Label | None) -> None:
        """Take over an entry of the ledger; None when nothing is known about it."""
        if label is None:
            self._unknown.add(context_id)
            entry = _Entry(TOP, self._clock.monotonic(), _Saved())
        else:
            entry = _Entry(bounded(label), self._clock.monotonic(), _Saved(label, label))
        self._entries[context_id] = entry
        self._entries.move_to_end(context_id)
        self._trim()

    def _live(self, context_id: str) -> _Entry | None:
        """The live entry, refreshed; an idle one moves to a tombstone."""
        entry = self._entries.get(context_id)
        if entry is None:
            return None
        now = self._clock.monotonic()
        if now - entry.seen > self._ttl:
            del self._entries[context_id]
            self._bury(context_id, entry)
            return None
        self._entries[context_id] = replace(entry, seen=now)
        self._entries.move_to_end(context_id)
        return entry

    def _revive(self, context_id: str) -> _Entry:
        """Bring a tombstoned or lost context back as a live entry; BOTTOM if new."""
        now = self._clock.monotonic()
        buried = self._tombs.pop(context_id, None)
        if buried is None:
            known_clean = context_id not in self._lost or context_id in self._cleared
            # A TOP from the filter is not in the ledger until something is observed.
            entry = _Entry(BOTTOM if known_clean else TOP, now, _Saved())
        else:
            entry = replace(buried, seen=now)
        if entry.label != BOTTOM or context_id in self._lost:
            self._entries[context_id] = entry
            self._entries.move_to_end(context_id)
            self._trim()
        return entry

    def _trim(self) -> None:
        while len(self._entries) > self._max:
            context_id, entry = self._entries.popitem(last=False)
            self._bury(context_id, entry)

    def _bury(self, context_id: str, entry: _Entry) -> None:
        if entry.label == BOTTOM and context_id not in self._lost:
            return
        self._tombs[context_id] = entry
        self._tombs.move_to_end(context_id)
        while len(self._tombs) > self._max_tombs:
            lost_id, lost = self._tombs.popitem(last=False)
            self._lose(lost_id, lost.label)

    def _lose(self, context_id: str, label: Label) -> None:
        if label == BOTTOM:
            return
        self._lost.add(context_id)
        self._cleared.pop(context_id, None)

    def _clear(self, context_id: str) -> None:
        self._cleared[context_id] = None
        self._cleared.move_to_end(context_id)
        while len(self._cleared) > self._max_tombs:
            # Dropping a cleared id makes that context read TOP again: fail closed.
            self._cleared.popitem(last=False)
