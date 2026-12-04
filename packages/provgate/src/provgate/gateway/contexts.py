"""Mode B context labels.

Responsibility: hold one label per client context (ADR 0008: the process for
stdio, the bearer token for HTTP), the join of every result returned in that
context, and answer what it is now. The label only rises (in the
``flows_to`` order) until ``reset`` clears that one context.

Bound and eviction: at most ``max_contexts`` entries; the least recently used
entry is evicted when a new context would exceed the bound, and an entry idle
for longer than ``ttl_seconds`` (monotonic clock) is dropped when next read.
Eviction and expiry forget a label, which relaxes that context: size the
bound above the number of issued tokens and the TTL above the longest idle
gap of a real agent session. Mode B is coarse by design: the gateway cannot
see which earlier result influenced which argument of a label-unaware
client, so it assumes all of them did. That over-blocks and never
under-blocks. This module must not decide policy.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass

from provgate.labels import BOTTOM, Label
from provgate.ports import Clock


@dataclass(frozen=True, slots=True)
class _Entry:
    label: Label
    seen: float


class ContextStore:
    __slots__ = ("_clock", "_entries", "_max", "_ttl")

    def __init__(self, max_contexts: int, ttl_seconds: float, clock: Clock) -> None:
        if max_contexts < 1:
            raise ValueError("max_contexts must be at least 1")
        self._max = max_contexts
        self._ttl = ttl_seconds
        self._clock = clock
        self._entries: OrderedDict[str, _Entry] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    def label(self, context_id: str) -> Label:
        """The context label now; BOTTOM for a new, reset or expired context."""
        entry = self._live(context_id)
        return BOTTOM if entry is None else entry.label

    def observe(self, context_id: str, label: Label) -> Label:
        """Join ``label`` into the context and return the new context label."""
        entry = self._live(context_id)
        joined = label if entry is None else entry.label.join(label)
        self._entries[context_id] = _Entry(joined, self._clock.monotonic())
        self._entries.move_to_end(context_id)
        while len(self._entries) > self._max:
            self._entries.popitem(last=False)
        return joined

    def reset(self, context_id: str) -> bool:
        """Forget exactly one context. True when it existed."""
        return self._entries.pop(context_id, None) is not None

    def context_ids(self) -> list[str]:
        return sorted(self._entries)

    def _live(self, context_id: str) -> _Entry | None:
        entry = self._entries.get(context_id)
        if entry is None:
            return None
        if self._clock.monotonic() - entry.seen > self._ttl:
            del self._entries[context_id]
            return None
        self._entries.move_to_end(context_id)
        return entry
