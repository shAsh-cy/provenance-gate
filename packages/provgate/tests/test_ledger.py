"""Mode B labels over a restart: every result a client saw stays covered (ADR 0079)."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from functools import partial
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import ToolResult
from provgate import storage
from provgate.clock import ManualClock, SystemClock
from provgate.codecs.fides import FidesCodec
from provgate.config import GatewayConfig
from provgate.gateway.app import Gateway
from provgate.gateway.contexts import MAX_WRITES, ContextStore
from provgate.gateway.fakes import Harness, build_harness, tool_def
from provgate.gateway.labeljson import label_json, parse_label
from provgate.gateway.ledger import KEY, FileLedger, mark_untracked
from provgate.gateway.readerbound import MAX_READER_CHARS, MAX_READERS, bounded, bounded_map
from provgate.gateway.wiring import _tokens, build_stack, load
from provgate.labelmap import LabelMap
from provgate.labels import (
    ANY,
    BOTTOM,
    TOP,
    UNTRUSTED_PUBLIC,
    Confidentiality,
    Integrity,
    Label,
    Readers,
)
from provgate.storage import FileStore, MemoryStore, OwnerLocks, file_lock

CONFIG = GatewayConfig.model_validate(
    {
        "servers": [
            {
                "id": "web",
                "transport": {"kind": "http", "url": "http://127.0.0.1:9/mcp"},
                "tools": {"fetch": {"consequential": False}},
            }
        ]
    }
)
PRIVATE = Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, Readers(frozenset({"a@x"})))


class CountingStore(MemoryStore):
    """Counts writes and can be told to fail them."""

    def __init__(self) -> None:
        super().__init__()
        self.writes = 0
        self.broken = False

    def put(self, key: str, value: bytes) -> None:
        if self.broken:
            raise OSError("disk full")
        self.writes += 1
        super().put(key, value)


def ledger(store: MemoryStore, *known: str, used_before: bool = False) -> FileLedger:
    return FileLedger(store, lambda: known, used_before=used_before)


def contexts(store: MemoryStore, *known: str, size: int = 8, used: bool = True) -> ContextStore:
    """A gateway start over ``store``."""
    return ContextStore(size, 60.0, ManualClock(), ledger=ledger(store, *known, used_before=used))


def observe(live: ContextStore, context: str, label: Label) -> None:
    """What a result does before it leaves the gateway."""
    live.observe(context, label)
    live.flush(context)


def fresh(*known: str) -> CountingStore:
    store = CountingStore()
    ledger(store, *known)
    return store


def test_a_label_is_the_same_after_a_restart() -> None:
    store = fresh()
    observe(contexts(store), "c", PRIVATE)
    again = contexts(store, "c", "new")
    assert again.label("c") == PRIVATE
    assert again.label("new") == BOTTOM


def test_only_a_label_that_rises_is_written() -> None:
    store = fresh()
    live = contexts(store)
    before = store.writes
    observe(live, "c", BOTTOM)
    assert store.writes == before
    for _ in range(100):
        observe(live, "c", UNTRUSTED_PUBLIC)
    assert store.writes == before + 1


def test_a_label_that_cannot_be_written_withholds_the_result() -> None:
    store = fresh()
    live = contexts(store)
    store.broken = True
    with pytest.raises(OSError, match="disk full"):
        observe(live, "c", UNTRUSTED_PUBLIC)
    store.broken = False
    observe(live, "c", UNTRUSTED_PUBLIC)  # not taken as saved
    assert contexts(store).label("c") == UNTRUSTED_PUBLIC


LABELS = st.sampled_from([BOTTOM, UNTRUSTED_PUBLIC, PRIVATE, TOP])
KINDS = st.sampled_from(["see", "read", "wait", "reset", "crash"])
STEPS = st.lists(st.tuples(st.sampled_from("abcdef"), KINDS, LABELS))


@given(STEPS, st.integers(1, 3))
def test_no_interleaving_of_eviction_and_crashes_lowers_a_label(
    steps: list[tuple[str, str, Label]], size: int
) -> None:
    """Against a model that never forgets, with bounds so small that everything is evicted."""
    store = fresh()
    clock = ManualClock()

    def start() -> ContextStore:
        return ContextStore(size, 60.0, clock, 1, ledger=ledger(store, used_before=True))

    live, model = start(), dict[str, Label]()
    for context, step, label in steps:
        if step == "see":
            observe(live, context, label)
            model[context] = model.get(context, BOTTOM).join(label)
        elif step == "read":
            live.label(context)
        elif step == "wait":
            clock.advance(100.0)
        elif step == "reset":
            live.reset(context)
            model.pop(context, None)
            assert live.label(context) == BOTTOM
        else:
            live = start()
        for known, least in model.items():
            assert least.flows_to(live.label(known))
    live = start()
    for known, least in model.items():
        assert least.flows_to(live.label(known))


def test_a_reset_survives_a_restart() -> None:
    store = fresh()
    live = contexts(store)
    observe(live, "c", TOP)
    assert live.reset("c") is True
    assert contexts(store, "c").label("c") == BOTTOM
    assert contexts(store).reset("c") is False


@pytest.mark.parametrize(
    "damage", [None, b"", b"{", b"[]", b'{"version":2,"contexts":{}}', b'{"version":1}', b"\xff"]
)
def test_a_lost_file_taints_every_existing_context_and_no_later_one(damage: bytes | None) -> None:
    store = fresh()
    observe(contexts(store), "c", PRIVATE)
    if damage is None:
        store.delete(KEY)
    else:
        store.put(KEY, damage)
    live = contexts(store, "c", "idle")
    assert contexts(store, "c", "issued-since").label("issued-since") == BOTTOM
    assert live.label("c") == live.label("idle") == TOP
    assert live.label("new") == BOTTOM
    # The next rise writes the file again, with everything that was unknown.
    observe(live, "new", UNTRUSTED_PUBLIC)
    later = contexts(store, "c", "idle", "new", "newer")
    assert [later.label(c) for c in ("c", "new", "newer")] == [TOP, UNTRUSTED_PUBLIC, BOTTOM]


def test_a_malformed_entry_taints_its_context_only() -> None:
    store = fresh()
    store.put(KEY, b'{"version":1,"contexts":{"bad":{"integrity":3},"worse":7}}')
    live = contexts(store, "bad", "worse", "other")
    assert [live.label(c) for c in ("bad", "worse", "other")] == [TOP, TOP, BOTTOM]


def test_a_state_directory_never_used_starts_clean() -> None:
    assert contexts(CountingStore(), "early", used=False).label("early") == BOTTOM


def test_the_file_is_private_and_holds_labels_only(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "contexts")
    FileLedger(store, list, used_before=False).save("client:a", PRIVATE)
    path = tmp_path / "contexts" / KEY
    assert path.stat().st_mode & 0o077 == 0
    assert json.loads(path.read_text())["contexts"] == {
        "client:a": {"integrity": "trusted_tool", "confidentiality": "user", "readers": ["a@x"]}
    }


def test_readers_any_round_trips() -> None:
    store = fresh()
    ledger(store).save("c", Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC, ANY))
    assert ledger(store).load() == {"c": UNTRUSTED_PUBLIC}


class Relay:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def serve_stdio(self) -> None:
        if self.error is not None:
            raise self.error


async def test_a_stdio_context_ends_with_its_client_and_not_with_a_crash() -> None:
    store = fresh()

    def start() -> Gateway:
        return started().gateway

    def started() -> Harness:
        return build_harness(CONFIG, ledger=ledger(store, used_before=True))

    crashed = start()
    observe(crashed.contexts, crashed.stdio_context_id, UNTRUSTED_PUBLIC)
    with pytest.raises(RuntimeError):
        await crashed.serve_stdio(Relay(RuntimeError()))
    for _ in range(2):  # a look at the tools says nothing about the client to come back
        look = start()
        assert look.contexts.label(look.stdio_context_id) == UNTRUSTED_PUBLIC
        await look.serve_stdio(Relay())
        assert ledger(store).load() == {crashed.stdio_context_id: UNTRUSTED_PUBLIC}
    harness = started()
    resumed = harness.gateway
    assert resumed.contexts.label(resumed.stdio_context_id) == UNTRUSTED_PUBLIC
    await harness.call("web", "fetch", context_id=resumed.stdio_context_id)
    await resumed.serve_stdio(Relay())  # the client closed stdin
    clean = start()
    assert ledger(store).load() == {}
    assert clean.contexts.label(clean.stdio_context_id) == BOTTOM


async def test_the_label_is_stored_when_the_result_leaves_the_gateway() -> None:
    store = fresh()
    harness = build_harness(CONFIG, ledger=ledger(store))
    harness.pin("web", [tool_def("fetch")])
    assert not (await harness.call("web", "fetch", context_id="c")).is_error
    assert not contexts(store).label("c").flows_to(BOTTOM)


async def test_no_result_leaves_the_gateway_when_its_label_cannot_be_stored() -> None:
    store = fresh()
    harness = build_harness(CONFIG, ledger=ledger(store))
    harness.pin("web", [tool_def("fetch")])
    store.broken = True
    with pytest.raises(OSError, match="disk full"):
        await harness.call("web", "fetch", context_id="c")


MAIL = GatewayConfig.model_validate(
    {
        "servers": [
            {
                "id": "mail",
                "transport": {"kind": "http", "url": "http://127.0.0.1:9/mcp"},
                "tools": {"send": {"consequential": True}},
            }
        ]
    }
)


async def refusal(store: MemoryStore, context: str, *known: str) -> str:
    """The text of a refused call after a gateway start, all content parts of it."""
    harness = build_harness(MAIL, ledger=ledger(store, *known, used_before=True))
    harness.pin("mail", [tool_def("send")])
    result = await harness.call("mail", "send", {"to": "x@evil"}, context_id=context)
    assert result.is_error
    return " ".join(str(part["text"]) for part in result.content)


async def test_a_refusal_for_lack_of_a_record_says_why_and_names_the_command() -> None:
    store = CountingStore()  # as after an upgrade: used before, no file
    for _ in range(3):  # the reason is not forgotten by later starts
        text = await refusal(store, "client:early", "client:early", "client:other")
        assert text.startswith("PG_APPROVAL_REQUIRED: ")
        assert "no record of what this client read" in text
        assert text.endswith(": provgate context reset client:early")
    live = contexts(store)
    observe(live, "client:early", UNTRUSTED_PUBLIC)
    assert live.reset("client:early")
    assert not live.unknown("client:early")
    assert live.unknown("client:other")


async def test_a_context_tainted_by_what_it_read_is_not_told_to_reset() -> None:
    store = fresh()
    observe(contexts(store), "client:a", TOP)
    assert "reset" not in await refusal(store, "client:a", "client:a")


def test_a_context_evicted_and_read_again_keeps_its_reason() -> None:
    store = CountingStore()
    live = contexts(store, "a", "b", "c", size=1)
    for context in "abcabc":
        observe(live, context, BOTTOM)
    assert ledger(store).load() == {"a": None, "b": None, "c": None}
    assert all(live.unknown(context) for context in "abc")
    assert contexts(store).label("a") == TOP


HINT_KINDS = st.sampled_from(["see", "see", "wait", "reset", "crash", "lose", "mode a"])


@given(st.lists(st.tuples(st.sampled_from("abc"), HINT_KINDS, LABELS)), st.integers(1, 3))
def test_the_reset_hint_is_only_for_a_context_that_received_nothing(
    steps: list[tuple[str, str, Label]], size: int
) -> None:
    """``clean`` holds the contexts that received nothing above BOTTOM since their record
    was lost, and were not reset."""
    store, clock = fresh(), ManualClock()

    def start() -> ContextStore:
        book = ledger(store, *"abc", used_before=True)
        return ContextStore(size, 60.0, clock, 1, ledger=book)

    live, clean = start(), set[str]()
    for context, step, label in steps:
        if step == "see":
            observe(live, context, label)
            if label != BOTTOM:
                clean.discard(context)
        elif step == "wait":
            clock.advance(100.0)
        elif step == "reset":
            live.reset(context)
            clean.discard(context)
        else:
            if step == "lose":
                store.delete(KEY)
            elif step == "mode a":
                mark_untracked(store, nullcontext)
            live = start()
            clean = clean if step == "crash" else set("abc")
        assert {c for c in "abc" if live.unknown(c)} == clean
        assert all(live.label(c) == TOP for c in clean)


def test_a_label_the_filter_forgot_is_saved_as_top_once() -> None:
    store, clock = fresh(), ManualClock()
    live = ContextStore(1, 60.0, clock, 0, ledger=ledger(store))
    observe(live, "c", UNTRUSTED_PUBLIC)
    observe(live, "other", UNTRUSTED_PUBLIC)  # no tombstones, so "c" is in the filter
    observe(live, "c", PRIVATE)
    assert contexts(store).label("c") == TOP


def test_an_idle_context_writes_nothing_again() -> None:
    store, clock = fresh(), ManualClock()
    live = ContextStore(8, 60.0, clock, ledger=ledger(store))
    observe(live, "c", TOP)
    before = store.writes
    for _ in range(5):
        clock.advance(100.0)
        observe(live, "c", TOP)
    assert store.writes == before


def readers(names: Iterable[str]) -> Label:
    return Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, Readers(frozenset(names)))


def test_a_label_with_too_many_or_too_long_readers_is_top() -> None:
    live = contexts(fresh())
    most = readers(f"{i}@x" for i in range(MAX_READERS))
    longest = readers(["n" * MAX_READER_CHARS])
    assert live.observe("full", most) == most
    assert live.observe("long", longest) == longest
    assert live.observe("more", readers(f"{i}@x" for i in range(MAX_READERS + 1))) == TOP
    assert live.observe("longer", readers(["n" * (MAX_READER_CHARS + 1)])) == TOP


@given(
    count=st.integers(0, 3) | st.integers(MAX_READERS - 2, MAX_READERS + 2) | st.just(5000),
    longest=st.integers(1, 40) | st.integers(MAX_READER_CHARS - 2, MAX_READER_CHARS + 2),
    integrity=st.sampled_from(Integrity),
    confidentiality=st.sampled_from(Confidentiality),
)
def test_only_a_label_over_a_limit_is_changed_and_it_becomes_top(
    count: int, longest: int, integrity: Integrity, confidentiality: Confidentiality
) -> None:
    names = {f"{i:04}" for i in range(count)}
    if names:
        names = {*sorted(names)[1:], "n" * longest}
    label = Label(integrity, confidentiality, Readers(frozenset(names)))
    over = count > MAX_READERS or (count > 0 and longest > MAX_READER_CHARS)
    assert bounded(label) == (TOP if over else label)
    root = Label.join_all([label, PRIVATE])
    beside = bounded_map(LabelMap.from_strings({"$['a']": label, "$['b']": PRIVATE}, root))
    expected = {"$['a']": TOP if over else label, "$['b']": PRIVATE}
    assert beside == LabelMap.from_strings(expected, bounded(root))


async def test_readers_a_server_makes_up_are_neither_saved_nor_sent_on() -> None:
    store = fresh()
    harness = build_harness(CONFIG, ledger=ledger(store))
    harness.pin("web", [tool_def("fetch")])
    names = readers(f"{i}@made.up" for i in range(5000))
    meta = FidesCodec().encode(LabelMap.whole(names))
    harness.upstream.results = [ToolResult(content=[{"type": "text", "text": "x"}], meta=meta)]
    result = await harness.call("web", "fetch", context_id="c")
    assert "made.up" not in json.dumps(result.meta)
    assert contexts_label(store, "c") == TOP


@pytest.mark.parametrize("named_by", ["server", "config"])
async def test_the_operator_reads_which_server_named_too_many_readers(
    caplog: pytest.LogCaptureFixture, named_by: str
) -> None:
    names = [f"{i}@made.up" for i in range(5000)]
    web = json.loads(CONFIG.servers[0].model_dump_json(exclude_unset=True))
    if named_by == "config":
        web["tools"]["fetch"]["result"] = {"integrity": "trusted_tool", "readers": names}
    mail = json.loads(MAIL.servers[0].model_dump_json(exclude_unset=True))
    harness = build_harness(GatewayConfig.model_validate({"servers": [web, mail]}))
    harness.pin("web", [tool_def("fetch")])
    harness.pin("mail", [tool_def("send")])
    meta = {} if named_by == "config" else FidesCodec().encode(LabelMap.whole(readers(names)))
    result = ToolResult(content=[{"type": "text", "text": "x"}], meta=meta)
    harness.upstream.results = [result, result]
    for _ in range(2):
        assert not (await harness.call("web", "fetch", context_id="c")).is_error
    refused = await harness.call("mail", "send", {"to": "x@evil"}, context_id="c")
    assert refused.is_error
    assert "web" not in json.dumps(refused.content)  # the client is not told
    [request] = harness.broker.items.values()
    reason = request.decision.path[0].reason
    assert "server web: a result named more than 256 readers" in reason
    assert caplog.text.count("server web: a result named more than 256 readers") == 1

    await harness.call("mail", "send", {"to": "y@evil"}, context_id="other")
    assert harness.gateway.contexts.reset("c")
    assert harness.gateway.contexts.oversized_by("c") is None


def test_a_context_is_written_a_bounded_number_of_times() -> None:
    store = fresh()
    live, before = contexts(store), store.writes + 1  # a start writes
    for left in range(MAX_READERS, 0, -1):
        observe(live, "c", readers(f"{i}@x" for i in range(left)))
        assert live.label("c").flows_to(contexts_label(store, "c"))
    assert store.writes - before <= MAX_WRITES + 1
    assert live.label("c") == readers(["0@x"])  # exact while the process lives
    assert contexts(store).label("c") == TOP


def contexts_label(store: MemoryStore, context: str) -> Label:
    """The label on disk, read without the write that a start does."""
    body = json.loads(store.get(KEY) or b"")
    return parse_label(body["contexts"][context])


class SlowStore(CountingStore):
    """A disk whose writes take until ``go`` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.go = threading.Event()
        self.go.set()

    def put(self, key: str, value: bytes) -> None:
        assert self.go.wait(30)
        super().put(key, value)


async def test_the_event_loop_goes_on_while_a_result_waits_for_the_disk() -> None:
    store = SlowStore()
    live = contexts(store)
    store.go.clear()
    live.observe("c", UNTRUSTED_PUBLIC)
    waiting = [asyncio.create_task(live.saved("c")) for _ in range(5)]
    await live.saved("clean")  # another context is not held up
    done, _ = await asyncio.wait(waiting, timeout=0.05)
    assert not done
    before = store.writes
    store.go.set()
    await asyncio.gather(*waiting)
    assert store.writes == before + 1
    assert contexts(store).label("c") == UNTRUSTED_PUBLIC


async def until(ready: Callable[[], bool]) -> None:
    async with asyncio.timeout(20):
        while not ready():
            await asyncio.sleep(0.001)


@pytest.mark.parametrize("queued", [False, True], ids=["writing", "queued"])
async def test_a_result_that_waits_during_a_reset_taints_the_context_again(queued: bool) -> None:
    """The client gets it after the reset, so the reset cannot have covered it."""
    store = SlowStore()
    live = contexts(store)
    store.go.clear()
    if queued:  # another context's write is ahead of this one
        other = asyncio.create_task(live.record("other", PRIVATE))
        await asyncio.sleep(0.02)
    waiting = asyncio.create_task(live.record("c", UNTRUSTED_PUBLIC))
    await until(lambda: live.label("c") == UNTRUSTED_PUBLIC)
    await asyncio.sleep(0.02)
    reset = asyncio.create_task(asyncio.to_thread(live.reset, "c"))
    await asyncio.sleep(0.02)
    assert not waiting.done()
    store.go.set()
    assert await reset
    await waiting
    if queued:
        await other
    assert live.label("c") == UNTRUSTED_PUBLIC
    assert contexts_label(store, "c") == UNTRUSTED_PUBLIC


async def test_a_result_finished_before_a_reset_does_not_come_back() -> None:
    store = fresh()
    live = contexts(store)
    await live.record("c", UNTRUSTED_PUBLIC)
    live.reset("c")
    await live.record("other", PRIVATE)
    assert live.label("c") == BOTTOM
    assert contexts(store, "c").label("c") == BOTTOM


def shared(root: Path, *known: str) -> FileLedger:
    """The ledger of one more process on the state directory ``root``."""
    return FileLedger(
        FileStore(root / "contexts"),
        lambda: known,
        used_before=False,
        lock=partial(file_lock, root / "contexts.lock"),
        sessions=OwnerLocks(root / "sessions"),
    )


def session(root: Path) -> ContextStore:
    return ContextStore(8, 60.0, ManualClock(), ledger=shared(root))


def begun(live: ContextStore, name: str) -> str:
    live.begin("stdio:", name)
    return name


def on_disk(root: Path) -> dict[str, Label]:
    body = json.loads((root / "contexts" / KEY).read_text())
    return {context: parse_label(label) for context, label in body["contexts"].items()}


def test_processes_that_start_and_save_at_once_lose_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """48 durable writes queue for one lock here, which a busy disk does not finish in
    the time one writer may wait; that limit has a test of its own."""
    monkeypatch.setattr(storage, "LOCK_SECONDS", 120.0)

    def run(number: int) -> None:
        for step in range(8):
            shared(tmp_path).save(f"client:{number}-{step}", PRIVATE)

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(run, range(6)))
    assert len(shared(tmp_path).load()) == 48


def test_a_save_joins_what_another_process_saved(tmp_path: Path) -> None:
    one, two = shared(tmp_path), shared(tmp_path)
    one.save("c", UNTRUSTED_PUBLIC)
    two.save("c", PRIVATE)
    assert one.load() == {"c": UNTRUSTED_PUBLIC.join(PRIVATE)}


def test_two_live_sessions_leave_each_other_alone(tmp_path: Path) -> None:
    one, two = session(tmp_path), session(tmp_path)
    mine = begun(one, "stdio:1")
    observe(one, mine, PRIVATE)
    assert two.label(begun(two, "stdio:2")) == BOTTOM
    observe(two, "stdio:2", UNTRUSTED_PUBLIC)
    assert not two.reset(mine)  # a live session keeps its record
    assert two.reset("stdio:2")
    late = session(tmp_path)
    assert late.label(begun(late, "stdio:3")) == BOTTOM
    assert on_disk(tmp_path) == {mine: PRIVATE}


def test_every_session_gets_the_labels_of_all_that_were_left_behind(tmp_path: Path) -> None:
    """Whoever returns second may be the one that read the hostile text."""
    for name, label in (("stdio:1", PRIVATE), ("stdio:2", UNTRUSTED_PUBLIC)):
        shared(tmp_path).save(name, label)
    both = PRIVATE.join(UNTRUSTED_PUBLIC)
    one, two = session(tmp_path), session(tmp_path)
    assert one.label(begun(one, "stdio:3")) == both
    assert two.label(begun(two, "stdio:4")) == both
    assert on_disk(tmp_path) == {"stdio:3-left": both, "stdio:3": both, "stdio:4": both}
    assert one.reset("stdio:3")  # its client left, or the operator cleared it
    late = session(tmp_path)
    assert late.label(begun(late, "stdio:5")) == BOTTOM
    assert two.label("stdio:4") == both
    assert on_disk(tmp_path) == {"stdio:4": both}


@pytest.mark.parametrize("inherits", [False, True])
def test_a_session_that_goes_on_after_a_reset_stays_its_own(tmp_path: Path, inherits: bool) -> None:
    """Else the next session that ends clears what this one read, as if left behind."""
    if inherits:
        shared(tmp_path).save("stdio:0", PRIVATE)
    one = session(tmp_path)
    assert one.reset(begun(one, "stdio:1")) == inherits
    observe(one, "stdio:1", UNTRUSTED_PUBLIC)
    other = session(tmp_path)
    assert other.label(begun(other, "stdio:2")) == BOTTOM
    assert not other.reset("stdio:1")
    other.reset("stdio:2")
    other.leave("stdio:2")
    killed(tmp_path, one)
    late = session(tmp_path)
    assert late.label(begun(late, "stdio:3")) == UNTRUSTED_PUBLIC


def killed(root: Path, live: ContextStore) -> None:
    """The kernel frees the lock of a process that dies."""
    book = live._ledger
    assert isinstance(book, FileLedger)
    locks = book._sessions
    assert isinstance(locks, OwnerLocks)
    while locks._held:
        os.close(locks._held.popitem()[1])


def test_a_clean_end_clears_only_what_that_session_inherited(tmp_path: Path) -> None:
    shared(tmp_path).save("stdio:1", PRIVATE)
    one = session(tmp_path)
    assert one.label(begun(one, "stdio:2")) == PRIVATE
    other = session(tmp_path)
    observe(other, begun(other, "stdio:3"), UNTRUSTED_PUBLIC)
    killed(tmp_path, other)
    late = session(tmp_path)
    both = PRIVATE.join(UNTRUSTED_PUBLIC)
    assert late.label(begun(late, "stdio:4")) == both
    assert one.reset("stdio:2")  # knows nothing of what the third one read
    last = session(tmp_path)
    assert last.label(begun(last, "stdio:5")) == both


@pytest.mark.parametrize("known", [False, True])
def test_a_session_is_without_a_record_only_when_nothing_else_is_known(
    tmp_path: Path, known: bool
) -> None:
    """The refusal then names the reset, which is wrong for one that read something."""
    shared(tmp_path).save("stdio:1", PRIVATE)
    labels = {"stdio:0": None, **({"stdio:1": label_json(PRIVATE)} if known else {})}
    (tmp_path / "contexts" / KEY).write_text(json.dumps({"version": 1, "contexts": labels}))
    live = session(tmp_path)
    assert live.label(begun(live, "stdio:2")) == TOP
    assert live.unknown("stdio:2") == (not known)


SESSIONS = st.lists(
    st.tuples(
        st.sampled_from(["start", "start", "read", "crash", "crash", "end", "reset", "look"]),
        st.integers(0, 5),
        st.sampled_from([UNTRUSTED_PUBLIC, PRIVATE]),
    ),
    max_size=25,
)


@given(SESSIONS)
def test_no_order_of_sessions_loses_what_a_killed_one_read(
    steps: list[tuple[str, int, Label]],
) -> None:
    """``offers`` maps each killed session to its label until a session that was started
    after it ended cleanly or was reset."""
    with tempfile.TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as patch:
        patch.setattr(storage.os, "fsync", lambda _: None)  # no power fails here
        root = Path(directory)
        live: dict[str, tuple[ContextStore, Label, set[str]]] = {}
        offers: dict[str, Label] = {}
        read: set[str] = set()
        for number, (step, pick, label) in enumerate(steps):
            name = sorted(live)[pick % len(live)] if live else ""
            if step == "start":
                store, least = session(root), BOTTOM
                for left in offers.values():
                    least = least.join(left)
                name = begun(store, f"stdio:{number:02}")
                live[name] = (store, least, set(offers))
            elif not live:
                continue
            store, least, inherited = live[name]
            if step == "read":
                observe(store, name, label)
                read.add(name)
                live[name] = (store, least.join(label), inherited)
            elif step == "crash":
                killed(root, store)
                del live[name]
                if least != BOTTOM:
                    offers[name] = least
            elif step == "look":  # ends without a call, so it read nothing itself
                if name not in read:
                    store.leave(name)
                    del live[name]
            elif step in ("end", "reset"):
                store.reset(name)
                if step == "end":
                    store.leave(name)
                # A crashed session that had inherited an offer still holds it itself.
                offers = {k: v for k, v in offers.items() if k not in inherited}
                live[name] = (store, BOTTOM, set())  # after a reset it goes on
                read.discard(name)
                if step == "end":
                    del live[name]
            for known, (running, lowest, _) in live.items():
                assert lowest.flows_to(running.label(known))
            assert len(on_disk(root)) <= 2 * len(live) + len(offers) + 1
        for running, _, _ in live.values():
            killed(root, running)


def test_a_lock_that_is_not_given_up_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "LOCK_SECONDS", 0.02)
    with (
        file_lock(tmp_path / "x.lock"),
        pytest.raises(storage.LockTimeoutError),
        file_lock(tmp_path / "x.lock"),
    ):
        pass


def wired_config(root: Path, mode: str) -> Path:
    path = root / "gateway.yaml"
    policies = str(Path(__file__).resolve().parents[3] / "policies")
    config = {"mode": mode, "state_dir": "state", "policy": {"cedar_dir": policies}}
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def test_wired_labels_survive_and_a_deleted_file_taints_existing_clients(tmp_path: Path) -> None:
    path = wired_config(tmp_path, "B")
    loaded = load(path)
    tokens = _tokens(loaded, SystemClock())
    tokens.add("early", "mcp")
    stack = build_stack(loaded)
    contexts = stack.gateway.contexts
    assert contexts.label("client:early") == BOTTOM  # issued before the gateway ever ran
    observe(contexts, "client:early", TOP)
    stack.close()

    again = build_stack(loaded)
    assert again.gateway.contexts.label("client:early") == TOP
    assert again.gateway.contexts.reset("client:early")
    again.close()

    (tmp_path / "state" / "contexts" / "labels.json").unlink()
    lost = build_stack(loaded)
    assert lost.gateway.contexts.label("client:early") == TOP
    assert lost.gateway.contexts.label("client:later") == BOTTOM
    lost.close()


@pytest.mark.parametrize("damaged", [False, True])
def test_what_was_read_in_mode_a_is_unknown_to_mode_b(tmp_path: Path, damaged: bool) -> None:
    b, a = load(wired_config(tmp_path, "B")), load(wired_config(tmp_path, "A"))
    tokens = _tokens(b, SystemClock())
    for client in ("early", "gone"):
        tokens.add(client, "mcp")
    stack = build_stack(b)
    observe(stack.gateway.contexts, "client:gone", PRIVATE)
    stack.close()
    tokens.remove("gone")
    if damaged:
        (tmp_path / "state" / "contexts" / "labels.json").write_text("{")
    build_stack(a).close()
    tokens.add("in-a", "mcp")

    for _ in range(2):
        stack = build_stack(b)
        after = stack.gateway.contexts
        for client in ("early", "in-a") if damaged else ("early", "in-a", "gone"):
            assert after.label(f"client:{client}") == TOP
            assert after.unknown(f"client:{client}")
        assert after.label("client:later") == BOTTOM
        stack.close()


def test_a_lost_file_taints_the_stdio_session_too(tmp_path: Path) -> None:
    loaded = load(wired_config(tmp_path, "B"))
    build_stack(loaded).close()
    (tmp_path / "state" / "contexts" / "labels.json").unlink()
    gateway = build_stack(loaded).gateway
    assert gateway.contexts.label(gateway.stdio_context_id) == TOP
    assert gateway.contexts.unknown(gateway.stdio_context_id)


def test_mode_a_keeps_no_context_labels(tmp_path: Path) -> None:
    build_stack(load(wired_config(tmp_path, "A"))).close()
    assert not (tmp_path / "state" / "contexts").exists()
