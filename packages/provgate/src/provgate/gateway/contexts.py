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
Only ``reset`` (an operator action) returns a context to BOTTOM. Mode B is
coarse by design: the gateway cannot see which earlier result influenced
which argument of a label-unaware client, so it assumes all of them did. This
module must not decide policy.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from dataclasses import dataclass

from provgate.labels import BOTTOM, TOP, Label
from provgate.ports import Clock

_FILTER_BITS = 1 << 16
_FILTER_HASHES = 3


@dataclass(frozen=True, slots=True)
class _Entry:
    label: Label
    seen: float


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
    __slots__ = ("_cleared", "_clock", "_entries", "_lost", "_max", "_max_tombs", "_tombs", "_ttl")

    def __init__(
        self,
        max_contexts: int,
        ttl_seconds: float,
        clock: Clock,
        max_tombstones: int | None = None,
    ) -> None:
        if max_contexts < 1:
            raise ValueError("max_contexts must be at least 1")
        self._max = max_contexts
        self._max_tombs = 4 * max_contexts if max_tombstones is None else max_tombstones
        self._ttl = ttl_seconds
        self._clock = clock
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._tombs: OrderedDict[str, Label] = OrderedDict()
        self._lost = _LostFilter()
        # Ids in the lost filter that an operator reset; bounded like tombstones.
        self._cleared: OrderedDict[str, None] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    def label(self, context_id: str) -> Label:
        """The context label now. BOTTOM only for a context never seen or reset
        since; a forgotten context reads as its last label or TOP."""
        entry = self._live(context_id)
        if entry is not None:
            return entry.label
        return self._revive(context_id)

    def observe(self, context_id: str, label: Label) -> Label:
        """Join ``label`` into the context and return the new context label."""
        entry = self._live(context_id)
        before = entry.label if entry is not None else self._revive(context_id)
        joined = before.join(label)
        self._entries[context_id] = _Entry(joined, self._clock.monotonic())
        self._entries.move_to_end(context_id)
        self._trim()
        return joined

    def reset(self, context_id: str) -> bool:
        """Return exactly one context to BOTTOM. True when it held a label."""
        existed = self._entries.pop(context_id, None) is not None
        existed = self._tombs.pop(context_id, None) is not None or existed
        if context_id in self._lost:
            self._clear(context_id)
            existed = True
        return existed

    def context_ids(self) -> list[str]:
        return sorted(self._entries)

    def _live(self, context_id: str) -> _Entry | None:
        """The live entry, refreshed; an idle one moves to a tombstone."""
        entry = self._entries.get(context_id)
        if entry is None:
            return None
        now = self._clock.monotonic()
        if now - entry.seen > self._ttl:
            del self._entries[context_id]
            self._bury(context_id, entry.label)
            return None
        self._entries[context_id] = _Entry(entry.label, now)
        self._entries.move_to_end(context_id)
        return entry

    def _revive(self, context_id: str) -> Label:
        """Bring a tombstoned or lost context back as a live entry; BOTTOM if new."""
        label = self._tombs.pop(context_id, None)
        if label is None:
            known_clean = context_id not in self._lost or context_id in self._cleared
            label = BOTTOM if known_clean else TOP
        if label != BOTTOM or context_id in self._lost:
            self._entries[context_id] = _Entry(label, self._clock.monotonic())
            self._entries.move_to_end(context_id)
            self._trim()
        return label

    def _trim(self) -> None:
        while len(self._entries) > self._max:
            context_id, entry = self._entries.popitem(last=False)
            self._bury(context_id, entry.label)

    def _bury(self, context_id: str, label: Label) -> None:
        if label == BOTTOM and context_id not in self._lost:
            return
        self._tombs[context_id] = label
        self._tombs.move_to_end(context_id)
        while len(self._tombs) > self._max_tombs:
            lost_id, lost_label = self._tombs.popitem(last=False)
            self._lose(lost_id, lost_label)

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
