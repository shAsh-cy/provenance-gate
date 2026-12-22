"""Approval broker: random operation sequences against a small model, and examples.

The model identifies calls by their index in a fixed list of distinct calls,
not by hash, so a weak binding (for example to the tool name only) shows up as
a consume that succeeds for the wrong call.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import ToolCall
from provgate.approvals.broker import (
    RULE_RATE_LIMIT,
    WINDOW_SECONDS,
    ApprovalBrokerImpl,
    ApprovalStateError,
    UnknownApprovalError,
    canonical_call_hash,
)
from provgate.canonical import canonical_json
from provgate.clock import ManualClock
from provgate.config import ApprovalConfig
from provgate.errors import ErrorCode
from provgate.labels import BOTTOM, UNTRUSTED_PUBLIC, Label, private_to
from provgate.ports import ArgLabel, Decision, FlowStep
from provgate.testing import json_values, labels

DENIED = Decision(
    False, "kernel:P-T", ErrorCode.DENIED_TRUSTED_ACTION, (FlowStep("pc", UNTRUSTED_PUBLIC, "low"),)
)
CONTEXTS = ("c1", "c2")
CALLS = (
    ("mail", "send", {"to": "bob", "body": "hi"}, ()),
    ("mail", "send", {"to": "mallory", "body": "hi"}, ()),
    ("mail", "send", {"to": "bob", "body": "hi"}, (ArgLabel("$['to']", UNTRUSTED_PUBLIC),)),
    ("bank", "send", {"to": "bob", "body": "hi"}, ()),
    ("mail", "delete", {"id": 1}, ()),
)


def call_of(index: int, context: str) -> tuple[ToolCall, str]:
    server, tool, args, arg_labels = CALLS[index]
    call = ToolCall(server, tool, dict(args), context, f"r{index}")
    return call, canonical_call_hash(call, arg_labels, BOTTOM)


# ---- binding --------------------------------------------------------------------------

calls = st.builds(
    ToolCall,
    server_id=st.sampled_from(["mail", "bank"]),
    tool=st.sampled_from(["send", "pay"]),
    arguments=st.dictionaries(st.sampled_from(["to", "amount", "body"]), json_values, max_size=3),
    context_id=st.sampled_from(CONTEXTS),
    request_id=st.text(max_size=3),
    meta=st.dictionaries(st.sampled_from(["trace", "progressToken"]), json_values, max_size=2),
)
arg_label_sets = st.lists(
    st.builds(ArgLabel, st.sampled_from(["$['to']", "$['body']"]), labels),
    max_size=2,
    unique_by=lambda a: a.path,
).map(tuple)


def bound(call: ToolCall, arg_labels: tuple[ArgLabel, ...], control: Label) -> object:
    return (
        call.server_id,
        call.tool,
        canonical_json(call.arguments),
        frozenset(arg_labels),
        control,
        canonical_json(call.meta),
        call.context_id,
    )


@given(calls, arg_label_sets, labels, calls, arg_label_sets, labels)
def test_call_hash_binds_every_component(a, la, ca, b, lb, cb) -> None:
    same = bound(a, la, ca) == bound(b, lb, cb)
    assert (canonical_call_hash(a, la, ca) == canonical_call_hash(b, lb, cb)) == same


def test_call_hash_binds_the_control_label_and_meta() -> None:
    call, _ = call_of(0, "c1")
    pc = private_to(BOTTOM.integrity, "alice")
    assert canonical_call_hash(call, (), BOTTOM) != canonical_call_hash(call, (), pc)
    traced = ToolCall(call.server_id, call.tool, call.arguments, "c1", "r0", {"trace": "t"})
    assert canonical_call_hash(call, (), BOTTOM) != canonical_call_hash(traced, (), BOTTOM)


def test_call_hash_ignores_request_id_and_label_order() -> None:
    call, _ = call_of(0, "c1")
    other = ToolCall(call.server_id, call.tool, call.arguments, "c1", "different")
    two = (ArgLabel("$['a']", BOTTOM), ArgLabel("$['b']", private_to(BOTTOM.integrity, "x")))
    assert canonical_call_hash(call, two, BOTTOM) == canonical_call_hash(
        other, tuple(reversed(two)), BOTTOM
    )


# ---- model-based sequences ----------------------------------------------------------------


@dataclass
class Held:
    call: int
    context: str
    created: float
    batch: bool
    status: str = "pending"


@dataclass
class Model:
    ttl: float
    per_minute: int
    held: dict[str, Held] = field(default_factory=dict)
    prompts: dict[str, list[float]] = field(default_factory=dict)

    def live(self, rec: Held, now: float) -> str:
        if rec.status in ("pending", "approved") and now >= rec.created + self.ttl:
            return "expired"
        return rec.status


ops = st.lists(
    st.one_of(
        st.tuples(st.just("request"), st.integers(0, len(CALLS) - 1), st.sampled_from(CONTEXTS)),
        st.tuples(st.just("approve"), st.integers(0, 30)),
        st.tuples(st.just("deny"), st.integers(0, 30)),
        st.tuples(
            st.just("consume"),
            st.integers(0, 30),
            st.integers(0, len(CALLS) - 1),
            st.sampled_from(CONTEXTS),
        ),
        st.tuples(st.just("advance"), st.sampled_from([0.5, 5.0, 30.0, 61.0, 150.0])),
    ),
    max_size=40,
)


def _request(broker, model, clock, index: int, context: str, ids: list[str]) -> None:
    call, call_hash = call_of(index, context)
    now = clock.monotonic()
    live = [
        (i, r)
        for i, r in model.held.items()
        if not r.batch
        and r.call == index
        and r.context == context
        and model.live(r, now) in ("pending", "approved")
    ]
    window = [t for t in model.prompts.get(context, []) if t > now - WINDOW_SECONDS]
    out = broker.request(call_hash, call, DENIED)
    if live:
        assert out.approval_id == live[0][0]
        return
    if len(window) >= model.per_minute:
        assert out.decision.rule == RULE_RATE_LIMIT
        assert out.decision.code == ErrorCode.APPROVAL_RATE_LIMITED
        assert out.call_hash != call_hash
        assert out.batched >= 1
        if out.approval_id not in model.held:
            model.held[out.approval_id] = Held(index, context, now, batch=True)
            ids.append(out.approval_id)
        return
    assert (out.status, out.call_hash, out.context_id) == ("pending", call_hash, context)
    assert out.decision == DENIED
    assert out.approval_id not in model.held
    model.held[out.approval_id] = Held(index, context, now, batch=False)
    model.prompts.setdefault(context, []).append(now)
    ids.append(out.approval_id)


def _decide(broker, model, clock, approval_id: str, verdict: str) -> None:
    rec = model.held[approval_id]
    status = model.live(rec, clock.monotonic())
    action = broker.approve if verdict == "approved" else broker.deny
    if status != "pending":
        with pytest.raises((ApprovalStateError, UnknownApprovalError)):
            action(approval_id)
        return
    assert action(approval_id).status == verdict
    rec.status = verdict


def _consume(broker, model, clock, approval_id: str, index: int, context: str) -> None:
    rec = model.held[approval_id]
    _, call_hash = call_of(index, context)
    expected = (
        not rec.batch
        and model.live(rec, clock.monotonic()) == "approved"
        and (rec.call, rec.context) == (index, context)
    )
    assert broker.consume(approval_id, call_hash, context) == expected
    if expected:
        rec.status = "used"


@given(st.floats(1.0, 200.0), st.integers(1, 5), ops)
def test_random_sequences_match_model(ttl: float, per_minute: int, sequence) -> None:
    clock = ManualClock()
    broker = ApprovalBrokerImpl(clock, ApprovalConfig(ttl_seconds=ttl, per_minute=per_minute))
    model = Model(ttl, per_minute)
    ids: list[str] = []
    taken: list[str] = []
    for op in sequence:
        kind = op[0]
        if kind == "request":
            _request(broker, model, clock, op[1], op[2], ids)
        elif kind == "advance":
            clock.advance(op[1])
        elif ids and kind in ("approve", "deny"):
            _decide(
                broker,
                model,
                clock,
                ids[op[1] % len(ids)],
                "approved" if kind == "approve" else "denied",
            )
        elif ids and kind == "consume":
            _consume(broker, model, clock, ids[op[1] % len(ids)], op[2], op[3])
        now = clock.monotonic()
        for context, times in model.prompts.items():
            recent = [t for t in times if t > now - WINDOW_SECONDS]
            assert len(recent) <= per_minute, context
        expected_pending = {i for i, r in model.held.items() if model.live(r, now) == "pending"}
        assert {r.approval_id for r in broker.pending()} == expected_pending
        ended = broker.take_expired()
        assert all(r.status == "expired" for r in ended)
        taken += [r.approval_id for r in ended]
        expired = [i for i, r in model.held.items() if model.live(r, now) == "expired"]
        assert sorted(taken) == sorted(expired)  # each one once, and no other
        left = [
            r.created + ttl - now
            for r in model.held.values()
            if model.live(r, now) in ("pending", "approved")
        ]
        assert broker.seconds_to_expiry() == (pytest.approx(min(left)) if left else None)


# ---- examples ------------------------------------------------------------------------------


def test_approved_call_is_consumed_exactly_once() -> None:
    clock = ManualClock()
    broker = ApprovalBrokerImpl(clock, ApprovalConfig())
    call, call_hash = call_of(0, "c1")
    pending = broker.request(call_hash, call, DENIED)
    assert pending.decision.path == DENIED.path
    assert pending.expires_at == pending.created_at + 120
    broker.approve(pending.approval_id)
    assert not broker.consume(pending.approval_id, call_hash, "c2")
    assert broker.consume(pending.approval_id, call_hash, "c1")
    assert not broker.consume(pending.approval_id, call_hash, "c1")
    assert broker.get(pending.approval_id).status == "used"  # type: ignore[union-attr]


def test_approval_expires_after_ttl() -> None:
    clock = ManualClock()
    broker = ApprovalBrokerImpl(clock, ApprovalConfig(ttl_seconds=10))
    call, call_hash = call_of(0, "c1")
    request = broker.request(call_hash, call, DENIED)
    broker.approve(request.approval_id)
    clock.advance(10)
    assert not broker.consume(request.approval_id, call_hash, "c1")
    assert broker.get(request.approval_id).status == "expired"  # type: ignore[union-attr]
    clock.advance(11)
    broker.pending()
    assert broker.get(request.approval_id) is None
    with pytest.raises(UnknownApprovalError):
        broker.approve(request.approval_id)


def test_rate_limit_collapses_into_one_batch() -> None:
    clock = ManualClock()
    broker = ApprovalBrokerImpl(clock, ApprovalConfig(per_minute=2))
    out = [broker.request(*reversed(call_of(i, "c1")), DENIED) for i in range(5)]  # type: ignore[misc]
    assert len({o.approval_id for o in out[:2]}) == 2
    batch = out[-1]
    assert out[2].approval_id == batch.approval_id
    assert batch.batched == 3
    assert batch.arguments == {}
    broker.approve(batch.approval_id)
    _, first_hash = call_of(2, "c1")
    assert not broker.consume(batch.approval_id, first_hash, "c1")
    stats = broker.stats()
    assert (stats.prompts, stats.batched) == (2, 3)
    other = broker.request(*reversed(call_of(0, "c2")), DENIED)  # type: ignore[misc]
    assert other.status == "pending"
    clock.advance(WINDOW_SECONDS)
    fresh = broker.request(*reversed(call_of(4, "c1")), DENIED)  # type: ignore[misc]
    assert fresh.decision == DENIED


def test_auto_deny_counts_and_never_holds() -> None:
    broker = ApprovalBrokerImpl(ManualClock(), ApprovalConfig(auto_deny=True))
    call, call_hash = call_of(0, "c1")
    out = broker.request(call_hash, call, DENIED)
    assert out.status == "denied"
    assert out.auto_denied
    assert broker.pending() == []
    assert not broker.consume(out.approval_id, call_hash, "c1")
    assert broker.stats().auto_denied == 1


def test_only_an_auto_deny_is_marked_auto_denied() -> None:
    broker = ApprovalBrokerImpl(ManualClock(), ApprovalConfig())
    call, call_hash = call_of(0, "c1")
    original = broker.request(call_hash, call, DENIED)
    broker.approve(original.approval_id)
    again = broker.request(call_hash, call, DENIED)
    assert (again.approval_id, again.status, again.auto_denied) == (
        original.approval_id,
        "approved",
        False,
    )


def test_pending_is_capped() -> None:
    clock = ManualClock()
    broker = ApprovalBrokerImpl(clock, ApprovalConfig(per_minute=100), max_pending=3)
    ids = []
    for i in range(5):
        call, call_hash = call_of(i, "c1")
        ids.append(broker.request(call_hash, call, DENIED).approval_id)
    assert [r.approval_id for r in broker.pending()] == ids[2:]
    assert broker.stats().held == 3
    assert [r.approval_id for r in broker.take_expired()] == ids[:2]  # no longer usable
    assert broker.take_expired() == []


def test_rate_windows_are_swept() -> None:
    clock = ManualClock()
    broker = ApprovalBrokerImpl(clock, ApprovalConfig(per_minute=1), max_pending=2)
    for context in ("a", "b", "c"):
        call, call_hash = call_of(0, context)
        broker.request(call_hash, call, DENIED)
    clock.advance(WINDOW_SECONDS + 1)
    call, call_hash = call_of(1, "a")
    assert broker.request(call_hash, call, DENIED).status == "pending"
