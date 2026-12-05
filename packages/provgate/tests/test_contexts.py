"""Mode B context store: expiry and eviction fail closed (ADR 0050)."""

from __future__ import annotations

from provgate.clock import ManualClock
from provgate.gateway.contexts import ContextStore
from provgate.labels import BOTTOM, TOP, UNTRUSTED_PUBLIC


def test_idle_context_keeps_its_label_after_the_ttl() -> None:
    clock = ManualClock()
    store = ContextStore(4, 3600.0, clock)
    store.observe("c", UNTRUSTED_PUBLIC)
    for _ in range(61):
        clock.advance(60.0)
        assert store.label("c") == UNTRUSTED_PUBLIC
    clock.advance(7200.0)
    assert store.label("c") == UNTRUSTED_PUBLIC


def test_reads_refresh_the_ttl() -> None:
    clock = ManualClock()
    store = ContextStore(4, 100.0, clock)
    store.observe("c", UNTRUSTED_PUBLIC)
    for _ in range(5):
        clock.advance(90.0)
        store.label("c")
    assert store.context_ids() == ["c"]


def test_evicted_context_keeps_its_label() -> None:
    store = ContextStore(2, 3600.0, ManualClock())
    store.observe("tainted", UNTRUSTED_PUBLIC)
    for other in ("a", "b", "c"):
        store.observe(other, BOTTOM)
    assert "tainted" not in store.context_ids()
    assert store.label("tainted") == UNTRUSTED_PUBLIC


def test_overflowed_tombstone_reads_top_until_reset() -> None:
    store = ContextStore(1, 3600.0, ManualClock(), max_tombstones=1)
    store.observe("tainted", UNTRUSTED_PUBLIC)
    for other in ("a", "b", "c"):
        store.observe(other, UNTRUSTED_PUBLIC)
    assert store.label("tainted") == TOP
    assert store.reset("tainted") is True
    assert store.label("tainted") == BOTTOM


def test_memory_is_bounded_under_many_contexts() -> None:
    clock = ManualClock()
    store = ContextStore(8, 10.0, clock, max_tombstones=16)
    for i in range(5000):
        store.observe(f"c{i}", UNTRUSTED_PUBLIC)
        clock.advance(1.0)
    assert len(store) <= 8
    assert len(store._tombs) <= 16
    assert store.label("c0") == TOP


def test_new_and_clean_contexts_stay_bottom() -> None:
    clock = ManualClock()
    store = ContextStore(1, 10.0, clock)
    store.observe("clean", BOTTOM)
    clock.advance(100.0)
    assert store.label("clean") == BOTTOM
    assert store.label("never-seen") == BOTTOM
    assert store.reset("never-seen") is False
