"""The runtime's pre-check decides P-T and P-F exactly as the mode A gateway does.

The gateway side is built from its own parts: the request ``_meta`` the
runtime's transport would send, decoded by the gateway's mode A strategy,
recipients and endorsed recipients (ADR 0063) from the gateway's recipient
table, and the kernel's decision. With declassification turned off on both
sides they agree as well.

A third property draws mostly ``trusted_user`` labels and sinks that require
``trusted_user``: the case where the fides-gateway wire once lost the exact
integrity (ADR 0056). Drawn uniformly, it took 5,000 examples to reach that
case; biased, the ``check`` profile's 200 do.
"""

from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import ToolCall, ToolDef
from provgate import testing as kst
from provgate.codecs.fides import FidesCodec
from provgate.config import RecipientArg, ToolSpec
from provgate.errors import ErrorCode
from provgate.gateway.modes import ModeA
from provgate.gateway.recipients import Endorsement, NoEndorsement, RecipientTable
from provgate.labels import BOTTOM, USER_INPUT, Confidentiality, Integrity, Label, private_to
from provgate.policy.kernel import Kernel, compile_sink
from provgate.ports import Decision, PolicyRequest
from provgate_agent.catalog import ToolCatalog
from provgate_agent.policy import (
    CallLabels,
    Endorse,
    Violation,
    no_endorsement,
    recipients_of,
    user_endorsed,
    violations,
)
from provgate_agent.transport import request_meta

NAMES = ("to", "url", "cc", "body")
SELECTORS = (
    RecipientArg(path="$.to"),
    RecipientArg(path="$.to", extract="email_domain"),
    RecipientArg(path="$.url", extract="url_host"),
    RecipientArg(path="$.cc"),
    RecipientArg(path="$.cc[0]", extract="email_domain"),
)
TEXT = st.sampled_from(
    [
        "alice",
        "bob@mail.example",
        "https://bank.example/pay",
        "http://[::1",
        "no-at-sign",
        "",
        "mallory@",
    ]
)
VALUES = st.one_of(TEXT, st.lists(TEXT, max_size=3), kst.json_values)
SPECS = st.builds(
    ToolSpec,
    consequential=st.booleans(),
    required_integrity=st.sampled_from([i.wire for i in Integrity]),
    recipient_args=st.lists(st.sampled_from(SELECTORS), max_size=3, unique=True).map(tuple),
    open_world=st.booleans(),
)


TYPED = st.builds(Label, st.just(Integrity.TRUSTED_USER), st.sampled_from(list(Confidentiality)))
LABELS = st.one_of(kst.labels, TYPED)
"""Labels with ``trusted_user`` drawn often, so endorsement takes part."""
TRUST_BIASED = st.sampled_from(
    [Integrity.TRUSTED_USER] * 4 + [Integrity.TRUSTED_TOOL, Integrity.UNTRUSTED]
)
BIASED_LABELS = st.builds(Label, TRUST_BIASED, kst.confidentialities, kst.readers)
BIASED_SPECS = st.builds(
    ToolSpec,
    consequential=st.booleans(),
    required_integrity=st.sampled_from(["trusted_user"] * 4 + ["trusted_tool", "untrusted"]),
    recipient_args=st.lists(st.sampled_from(SELECTORS), max_size=2, unique=True).map(tuple),
    open_world=st.booleans(),
)
"""Sinks that mostly require ``trusted_user`` (ADR 0056)."""


def runtime_check(spec, arguments, labels, pc, endorse: Endorse = user_endorsed):
    entry = ToolCatalog([ToolDef("t", "", {"type": "object"})], {"t": spec}).get("t")
    assert entry is not None
    call_labels = CallLabels(labels, pc)
    recipients = recipients_of(entry.sink, arguments)
    endorsed = endorse(entry.sink, arguments, call_labels)
    return violations(spec, entry.sink, call_labels, recipients, endorsed), endorsed


def gateway_check(spec, arguments, labels, pc, endorsement: Endorsement | None = None):
    meta = request_meta(FidesCodec(), labels, pc, None)
    call = ToolCall("s", "t", arguments, "ctx", "1", meta)
    found = ModeA(FidesCodec()).labels_for(call)
    table = RecipientTable({("s", "t"): compile_sink(spec)}, {})
    chosen = endorsement if endorsement is not None else table
    endorsed = chosen.endorsed(call, found)
    request = PolicyRequest(
        "s", "t", spec, found.args, found.control, table.recipients(call), "user", endorsed
    )
    return Kernel("A").check(request), endorsed


def assert_agree(found: tuple[Violation, ...], decision: Decision) -> None:
    assert bool(found) == (not decision.allowed)
    if found:
        assert (found[0].rule, found[0].code) == (decision.rule, decision.code)


ARGUMENTS = st.dictionaries(st.sampled_from(NAMES), VALUES, max_size=4)


@given(SPECS, ARGUMENTS, st.data(), LABELS)
def test_runtime_pre_check_agrees_with_the_gateway_kernel(spec, arguments, data, pc):
    labels = {name: data.draw(LABELS) for name in arguments}
    found, runtime_endorsed = runtime_check(spec, arguments, labels, pc)
    decision, gateway_endorsed = gateway_check(spec, arguments, labels, pc)
    assert runtime_endorsed == gateway_endorsed
    assert_agree(found, decision)


@given(SPECS, ARGUMENTS, st.data(), LABELS)
def test_agreement_holds_with_declassification_off(spec, arguments, data, pc):
    labels = {name: data.draw(LABELS) for name in arguments}
    found, _ = runtime_check(spec, arguments, labels, pc, no_endorsement)
    decision, endorsed = gateway_check(spec, arguments, labels, pc, NoEndorsement())
    assert endorsed == ()
    assert_agree(found, decision)


@given(BIASED_SPECS, ARGUMENTS, st.data(), BIASED_LABELS)
def test_agreement_holds_where_trusted_user_is_required(spec, arguments, data, pc):
    labels = {name: data.draw(BIASED_LABELS) for name in arguments}
    found, runtime_endorsed = runtime_check(spec, arguments, labels, pc)
    decision, gateway_endorsed = gateway_check(spec, arguments, labels, pc)
    assert runtime_endorsed == gateway_endorsed
    assert_agree(found, decision)


def test_a_mode_a_trusted_user_argument_meets_a_trusted_user_sink():
    """ADR 0056: both sides allow a call whose arguments the user typed."""
    spec = ToolSpec(required_integrity="trusted_user")
    arguments = {"body": "pay the rent"}
    labels = {"body": USER_INPUT}
    found, _ = runtime_check(spec, arguments, labels, BOTTOM)
    assert found == ()
    decision, _ = gateway_check(spec, arguments, labels, BOTTOM)
    assert decision.allowed, decision


def test_a_typed_recipient_may_receive_user_data_on_both_sides():
    spec = ToolSpec(recipient_args=(RecipientArg(path="$.to"),))
    labels = {"to": USER_INPUT, "body": private_to(Integrity.TRUSTED_TOOL, "me")}
    arguments = {"to": "bob", "body": "report"}
    found, endorsed = runtime_check(spec, arguments, labels, BOTTOM)
    decision, _ = gateway_check(spec, arguments, labels, BOTTOM)
    assert (found, endorsed, decision.allowed) == ((), ("bob",), True)
    off, _ = runtime_check(spec, arguments, labels, BOTTOM, no_endorsement)
    assert [v.source for v in off] == ["body"]


def test_a_recipient_that_is_not_a_string_is_a_violation():
    spec = ToolSpec(recipient_args=(RecipientArg(path="$.to"),))
    private = private_to(Integrity.TRUSTED_USER, "alice")
    found, _ = runtime_check(
        spec, {"to": 42, "body": "hi"}, {"to": private, "body": private}, BOTTOM
    )
    assert [(v.rule, v.code) for v in found] == [("kernel:P-F", ErrorCode.DENIED_FLOW)] * 2


def test_pc_takes_part_in_permitted_flow():
    spec = ToolSpec(recipient_args=(RecipientArg(path="$.to"),))
    labels = {"to": USER_INPUT}
    pc = private_to(Integrity.TRUSTED_USER, "alice")
    found, _ = runtime_check(spec, {"to": "bob"}, labels, pc, no_endorsement)
    assert [(v.rule, v.source) for v in found] == [("kernel:P-F", "pc")]
    # With declassification on, a pc below trusted_user endorses nothing.
    tool_pc = private_to(Integrity.TRUSTED_TOOL, "alice")
    found, endorsed = runtime_check(spec, {"to": "bob"}, labels, tool_pc)
    assert endorsed == ()
    assert [(v.rule, v.source) for v in found] == [("kernel:P-F", "pc")]
    # A typed recipient under a trusted_user pc is a reader of that pc (ADR 0063).
    found, endorsed = runtime_check(spec, {"to": "bob"}, labels, pc)
    assert (found, endorsed) == ((), ("bob",))
