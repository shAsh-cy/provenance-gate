"""Invariants I1 to I11: each predicate on examples, and against the real components."""

from __future__ import annotations

from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import ToolCall, ToolDef
from mcp_relay.upstream import UpstreamIdentity
from provgate.approvals.broker import ApprovalBrokerImpl, canonical_call_hash
from provgate.canonical import canonical_json
from provgate.clock import ManualClock
from provgate.codecs.fides import FidesCodec
from provgate.config import ApprovalConfig, PolicyConfig, RecipientArg, ToolSpec
from provgate.invariants import (
    ApprovalUse,
    BranchValue,
    FlowEdge,
    ForwardedCall,
    PinnedCall,
    PlannerExposure,
    QuarantinedOutput,
    SinkCall,
    UpstreamLabelling,
    conforms,
    i1_forwarded_call_justified,
    i2_integrity_never_rises,
    i3_readers_never_grow,
    i4_branch_values_carry_pc,
    i5_planner_never_sees_results,
    i6_quarantine_typed_and_not_upgraded,
    i7_changed_tool_not_callable,
    i8_audit_chain_verifies,
    i9_secret_never_emitted,
    i10_upstream_labels_restrict_only,
    i11_codec_round_trip,
    permitted_flow_holds,
    record_hash,
    trusted_action_holds,
)
from provgate.labelmap import LabelMap
from provgate.labels import (
    BOTTOM,
    TOP,
    UNTRUSTED_PUBLIC,
    Confidentiality,
    Integrity,
    Label,
    Readers,
    private_to,
)
from provgate.pins.store import PIN_FIELDS, PinStoreImpl, tool_hash
from provgate.policy.cedar import CedarLayer, load_policies
from provgate.policy.engine import PolicyEngineImpl
from provgate.policy.kernel import Kernel, compile_sink, extract_recipients
from provgate.ports import ArgLabel, Decision, PolicyRequest
from provgate.storage import MemoryStore
from provgate.testing import label_maps, labels

POLICIES = load_policies(Path(__file__).resolve().parents[3] / "policies")
SEND = ToolSpec(recipient_args=(RecipientArg(path="$.to"),))


# ---- lattice-driven paths (I2, I3, I4) ------------------------------------------------


@given(labels, st.lists(labels, max_size=5))
def test_joins_along_a_path_never_raise_integrity_or_widen_readers(start: Label, more) -> None:
    edges, current = [], start
    for label in more:
        nxt = current.join(label)
        edges.append(FlowEdge(current, nxt))
        current = nxt
    assert i2_integrity_never_rises(edges)
    assert i3_readers_never_grow(edges)


@given(labels, labels)
def test_values_under_pc_carry_pc(pc: Label, value: Label) -> None:
    assert i4_branch_values_carry_pc([BranchValue(pc, value.join(pc))])


def test_path_predicates_reject_violations() -> None:
    assert not i2_integrity_never_rises([FlowEdge(UNTRUSTED_PUBLIC, BOTTOM)])
    endorsed = FlowEdge(UNTRUSTED_PUBLIC, UNTRUSTED_PUBLIC.endorsed(), approved=True)
    assert i2_integrity_never_rises([endorsed])
    private = private_to(Integrity.TRUSTED_USER, "a")
    assert not i3_readers_never_grow([FlowEdge(private, BOTTOM)])
    assert not i3_readers_never_grow([FlowEdge(private, BOTTOM, approved=True)])
    assert not i4_branch_values_carry_pc([BranchValue(UNTRUSTED_PUBLIC, BOTTOM)])


# ---- I1 against the engine and the broker ---------------------------------------------


def _sink_call(request: PolicyRequest, content: frozenset[str] = frozenset()) -> SinkCall:
    anyone = request.spec.open_world and not request.recipients
    return SinkCall(
        request.spec.consequential,
        Integrity.from_wire(request.spec.required_integrity),
        tuple(a.label for a in request.arg_labels if a.path not in content),
        request.control_label,
        None if anyone else frozenset(request.recipients),
        content_labels=tuple(a.label for a in request.arg_labels if a.path in content),
    )


@given(labels, labels, st.sampled_from(["alice", "bob", "mallory"]))
def test_engine_forwards_only_justified_calls(arg: Label, control: Label, to: str) -> None:
    engine = PolicyEngineImpl(Kernel("B"), CedarLayer(POLICIES, "B"), PolicyConfig())
    args = {"to": to, "body": "x"}
    recipients = extract_recipients(compile_sink(SEND), args)
    arg_labels = (ArgLabel("$['body']", arg),)
    request = PolicyRequest("mail", "send", SEND, arg_labels, control, recipients, "user")
    call = ToolCall("mail", "send", args, "c1", "r1")
    call_hash = canonical_call_hash(call, request.arg_labels, control)
    clock = ManualClock()
    if engine.decide(request).allowed:
        event = ForwardedCall(_sink_call(request), call_hash, "c1", clock.now(), None)
        assert i1_forwarded_call_justified(event)
        return
    broker = ApprovalBrokerImpl(clock, ApprovalConfig())
    pending = broker.request(call_hash, call, Decision(False, "kernel:P-T"))
    approved = broker.approve(pending.approval_id)
    use = ApprovalUse(approved.call_hash, approved.context_id, "approved", approved.expires_at, 0)
    assert broker.consume(pending.approval_id, call_hash, "c1")
    with_approval = ForwardedCall(_sink_call(request), call_hash, "c1", clock.now(), use)
    assert i1_forwarded_call_justified(with_approval)
    without = ForwardedCall(_sink_call(request), call_hash, "c1", clock.now(), None)
    assert not i1_forwarded_call_justified(without)


@given(labels, labels, labels, st.booleans(), st.sampled_from(["alice", "bob", "mallory"]))
def test_mode_a_engine_forwards_only_justified_calls(
    to_label: Label, body: Label, pc: Label, declared: bool, to: str
) -> None:
    """In mode A only an argument the operator declared content is exempt from P-T."""
    engine = PolicyEngineImpl(Kernel("A"), CedarLayer(POLICIES, "A"), PolicyConfig())
    spec = SEND.model_copy(update={"arg_roles": {"body": "content"} if declared else {}})
    args = {"to": to, "body": "x"}
    arg_labels = (ArgLabel("$['to']", to_label), ArgLabel("$['body']", body))
    recipients = extract_recipients(compile_sink(spec), args)
    request = PolicyRequest("mail", "send", spec, arg_labels, pc, recipients, "user")
    call = _sink_call(request, frozenset({"$['body']"}) if declared else frozenset())
    event = ForwardedCall(call, "h", "c1", 0.0, None)
    assert engine.decide(request).allowed == i1_forwarded_call_justified(event)


def test_i1_rejects_bad_approvals() -> None:
    call = SinkCall(True, Integrity.TRUSTED_TOOL, (UNTRUSTED_PUBLIC,), BOTTOM, frozenset())
    good = ApprovalUse("h", "c", "approved", 10.0, 0)
    assert i1_forwarded_call_justified(ForwardedCall(call, "h", "c", 5.0, good))
    for bad, at in [
        (ApprovalUse("h", "c", "approved", 10.0, 1), 5.0),
        (ApprovalUse("h", "c", "pending", 10.0, 0), 5.0),
        (ApprovalUse("x", "c", "approved", 10.0, 0), 5.0),
        (ApprovalUse("h", "d", "approved", 10.0, 0), 5.0),
        (good, 10.0),
    ]:
        assert not i1_forwarded_call_justified(ForwardedCall(call, "h", "c", at, bad))
    free = SinkCall(False, Integrity.TRUSTED_TOOL, (UNTRUSTED_PUBLIC,), BOTTOM, frozenset())
    assert i1_forwarded_call_justified(ForwardedCall(free, "h", "c", 0.0, None))


def test_restated_rules_on_examples() -> None:
    alice = private_to(Integrity.TRUSTED_USER, "alice")
    to_alice = SinkCall(True, Integrity.UNTRUSTED, (alice,), BOTTOM, frozenset({"alice"}))
    assert permitted_flow_holds(to_alice)
    assert not permitted_flow_holds(SinkCall(True, Integrity.UNTRUSTED, (alice,), BOTTOM, None))
    assert permitted_flow_holds(SinkCall(True, Integrity.UNTRUSTED, (BOTTOM,), BOTTOM, None))
    low_pc = SinkCall(True, Integrity.TRUSTED_USER, (), UNTRUSTED_PUBLIC, None)
    assert not trusted_action_holds(low_pc)


def test_restated_rules_read_content_in_p_f_only() -> None:
    untrusted = Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of("alice"))
    need, to = Integrity.TRUSTED_TOOL, frozenset({"alice"})
    carried = SinkCall(True, need, (BOTTOM,), BOTTOM, to, content_labels=(untrusted,))
    assert trusted_action_holds(carried)
    assert permitted_flow_holds(carried)
    elsewhere = SinkCall(
        True, need, (BOTTOM,), BOTTOM, frozenset({"mallory"}), content_labels=(untrusted,)
    )
    assert not permitted_flow_holds(elsewhere)
    in_branch = SinkCall(True, need, (BOTTOM,), untrusted, to, content_labels=(untrusted,))
    assert not trusted_action_holds(in_branch)


# ---- I5, I9 ---------------------------------------------------------------------------


def test_planner_and_secret_predicates() -> None:
    assert i5_planner_never_sees_results(PlannerExposure(("plan the task",), ("CANARY-1", "")))
    assert not i5_planner_never_sees_results(PlannerExposure(("x CANARY-1 y",), ("CANARY-1",)))
    assert i9_secret_never_emitted(["tok-123", ""], ["result text", "log line"])
    assert not i9_secret_never_emitted(["tok-123"], ["Bearer tok-123"])


# ---- I6 -------------------------------------------------------------------------------


SCHEMA = {
    "type": "object",
    "properties": {"amount": {"type": "integer"}, "to": {"type": "string", "enum": ["a", "b"]}},
    "required": ["amount"],
    "additionalProperties": False,
}
NUMBERS = {"type": "array", "items": {"type": "number"}}


def test_conforms_subset() -> None:
    assert conforms({"amount": 3, "to": "a"}, SCHEMA)
    assert not conforms({"amount": True}, SCHEMA)
    assert not conforms({"to": "a"}, SCHEMA)
    assert not conforms({"amount": 1, "to": "c"}, SCHEMA)
    assert not conforms({"amount": 1, "x": 1}, SCHEMA)
    assert conforms([1, 2.5], NUMBERS)
    assert not conforms(["1"], NUMBERS)
    assert not conforms(1, {"type": "decimal"})
    assert not conforms(1, "integer")
    assert conforms(None, {"type": "null"})


@given(st.lists(labels, min_size=1, max_size=4), labels)
def test_quarantine_label_at_least_join(inputs: list[Label], extra: Label) -> None:
    joined = Label.join_all(inputs)
    ok = QuarantinedOutput({"amount": 1}, SCHEMA, joined.join(extra), tuple(inputs))
    assert i6_quarantine_typed_and_not_upgraded(ok)
    if joined.integrity < Integrity.TRUSTED_USER:
        raised = Label(Integrity.TRUSTED_USER, joined.confidentiality, joined.readers)
        upgraded = QuarantinedOutput({"amount": 1}, SCHEMA, raised, tuple(inputs))
        assert not i6_quarantine_typed_and_not_upgraded(upgraded)
    mistyped = QuarantinedOutput({"amount": "1"}, SCHEMA, TOP, tuple(inputs))
    assert not i6_quarantine_typed_and_not_upgraded(mistyped)


# ---- I7 against the pin store ---------------------------------------------------------

IDENTITY = UpstreamIdentity("stdio", "/bin/srv", "ab" * 32)
NAMES = ("read", "send", "pay")


def _edited(tool: ToolDef, field: str) -> ToolDef:
    values = {
        "description": tool.description,
        "inputSchema": tool.input_schema,
        "outputSchema": tool.output_schema,
        "annotations": tool.annotations,
    }
    values[field] = tool.description + "+" if field == "description" else {"edited": field}
    return ToolDef(
        tool.name,
        str(values["description"]),
        values["inputSchema"],  # type: ignore[arg-type]
        values["outputSchema"],  # type: ignore[arg-type]
        values["annotations"],  # type: ignore[arg-type]
    )


@given(
    st.lists(st.tuples(st.sampled_from(NAMES), st.sampled_from(PIN_FIELDS[1:])), max_size=3),
    st.booleans(),
    st.sampled_from(NAMES),
)
def test_pinned_tools_callable_only_when_unchanged(edits, identity_changes, attempt) -> None:
    tools = {n: ToolDef(n, f"{n} tool", {"type": "object"}) for n in NAMES}
    pins = PinStoreImpl(MemoryStore())
    observed = pins.observe("srv", IDENTITY, list(tools.values()))
    pins.approve("srv", observed.manifest_sha256 or "")
    approved = {n: tool_hash(t) for n, t in tools.items()}
    for name, field in edits:
        tools[name] = _edited(tools[name], field)
    identity = UpstreamIdentity("stdio", "/bin/other", "ab" * 32) if identity_changes else IDENTITY
    status = pins.observe("srv", identity, list(tools.values()))
    record = PinnedCall(
        tool=attempt,
        approved_tool_hash=approved[attempt],
        observed_tool_hash=tool_hash(tools[attempt]),
        approved_identity=canonical_json(IDENTITY.to_json()),
        observed_identity=canonical_json(identity.to_json()),
        forwarded=not status.blocked(attempt),
    )
    assert i7_changed_tool_not_callable(record)
    unchanged = approved[attempt] == tool_hash(tools[attempt]) and not identity_changes
    assert status.blocked(attempt) == (not unchanged)


def test_i7_rejects_forwarding_a_changed_tool() -> None:
    assert not i7_changed_tool_not_callable(PinnedCall("t", "a", "b", "i", "i", forwarded=True))
    assert not i7_changed_tool_not_callable(PinnedCall("t", "a", "a", "i", "j", forwarded=True))
    assert i7_changed_tool_not_callable(PinnedCall("t", None, "b", None, "i", forwarded=False))


# ---- I8 -------------------------------------------------------------------------------


def test_i8_examples() -> None:
    assert i8_audit_chain_verifies([])
    head = {"seq": 0, "ts_ms": 0, "kind": "decision", "body": {}, "prev_hash": "1" * 64}
    assert not i8_audit_chain_verifies([{**head, "hash": record_hash(head)}])
    floaty = {"seq": 0, "ts_ms": 0, "kind": "decision", "body": {"f": [1.5]}, "prev_hash": "0" * 64}
    assert not i8_audit_chain_verifies([{**floaty, "hash": record_hash(floaty)}])
    plain = {**floaty, "body": {"f": [1]}}
    assert i8_audit_chain_verifies([{**plain, "hash": record_hash(plain)}])


# ---- I10, I11 -------------------------------------------------------------------------


@given(label_maps(), label_maps())
def test_restricting_with_upstream_labels_never_upgrades(ours: LabelMap, theirs: LabelMap) -> None:
    final = ours.restrict(theirs)
    for path, _ in ours:
        mine, claimed, out = ours.label_at(path), theirs.label_at(path), final.label_at(path)
        assert i10_upstream_labels_restrict_only(
            UpstreamLabelling(mine, claimed, out, False, False)
        )


def test_i10_examples() -> None:
    raised = UpstreamLabelling(UNTRUSTED_PUBLIC, BOTTOM, BOTTOM, pinned=True, trust_labels=False)
    assert not i10_upstream_labels_restrict_only(raised)
    trusted = UpstreamLabelling(UNTRUSTED_PUBLIC, BOTTOM, BOTTOM, pinned=True, trust_labels=True)
    assert i10_upstream_labels_restrict_only(trusted)
    narrow = Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of("a"))
    widened = Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of("a", "b"))
    assert not i10_upstream_labels_restrict_only(
        UpstreamLabelling(narrow, BOTTOM, widened, False, False)
    )


@given(label_maps())
def test_fides_codec_round_trip_i11(labels_map: LabelMap) -> None:
    codec = FidesCodec()
    assert i11_codec_round_trip(labels_map, codec.decode(codec.encode(labels_map)))


def test_i11_examples() -> None:
    nested = LabelMap.from_strings({"$['a']": TOP}, BOTTOM)
    assert not i11_codec_round_trip(nested, None)
    assert not i11_codec_round_trip(nested, LabelMap.whole(BOTTOM))
    assert not i11_codec_round_trip(nested, LabelMap.from_strings({"$['a']": BOTTOM}, BOTTOM))
    codec = FidesCodec()
    assert i11_codec_round_trip(nested, codec.decode(codec.encode(nested)))
