"""The runtime's pre-check decides P-T and P-F exactly as the mode A gateway does.

The gateway side is built from its own parts: the request ``_meta`` the
runtime's transport would send, decoded by the gateway's mode A strategy,
recipients and endorsed recipients (ADR 0063) from the gateway's recipient
table, and the kernel's decision. With declassification turned off on both
sides they agree as well. Sinks declare random argument roles (ADR 0076).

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
from provgate.labels import (
    BOTTOM,
    USER_INPUT,
    Confidentiality,
    Integrity,
    Label,
    Readers,
    private_to,
)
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

NAMES = ("to", "url", "cc", "body", "note")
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
ROLES = kst.arg_roles(("body", "note"))
"""Neither argument is ever a recipient; ``to``, ``url`` and ``cc`` may be."""
SPECS = st.builds(
    ToolSpec,
    consequential=st.booleans(),
    required_integrity=st.sampled_from([i.wire for i in Integrity]),
    recipient_args=st.lists(st.sampled_from(SELECTORS), max_size=3, unique=True).map(tuple),
    open_world=st.booleans(),
    arg_roles=ROLES,
)


TYPED = st.builds(Label, st.just(Integrity.TRUSTED_USER), st.sampled_from(list(Confidentiality)))
RECIPIENTS = ("alice", "bob@mail.example", "mail.example", "bank.example")
SHARED = st.builds(
    Label,
    kst.integrities,
    st.sampled_from([Confidentiality.USER, Confidentiality.SECRET]),
    st.frozensets(st.sampled_from(RECIPIENTS), min_size=1).map(Readers),
)
"""Private data whose readers name recipients the calls draw, often the recipient itself."""
LABELS = st.one_of(kst.labels, TYPED, SHARED)
"""Labels with ``trusted_user`` and with readers naming the call's recipients drawn often,
so endorsement and readers both take part, alone and together in one call."""
PCS = st.one_of(st.just(BOTTOM), LABELS)
"""``pc`` is often the bottom label, under which typed recipients are endorsed."""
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
    arg_roles=ROLES,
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
        "s", "t", spec, found.decided_on(), found.control, table.recipients(call), "user", endorsed
    )
    return Kernel("A").check(request), endorsed


def assert_agree(found: tuple[Violation, ...], decision: Decision) -> None:
    assert bool(found) == (not decision.allowed)
    if found:
        assert (found[0].rule, found[0].code) == (decision.rule, decision.code)


ARGUMENTS = st.dictionaries(st.sampled_from(NAMES), VALUES, max_size=5)


@given(SPECS, ARGUMENTS, st.data(), PCS)
def test_runtime_pre_check_agrees_with_the_gateway_kernel(spec, arguments, data, pc):
    labels = {name: data.draw(LABELS) for name in arguments}
    found, runtime_endorsed = runtime_check(spec, arguments, labels, pc)
    decision, gateway_endorsed = gateway_check(spec, arguments, labels, pc)
    assert runtime_endorsed == gateway_endorsed
    assert_agree(found, decision)


@given(SPECS, ARGUMENTS, st.data(), PCS)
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


ADDRESSED_SPECS = st.builds(
    ToolSpec,
    consequential=st.booleans(),
    required_integrity=st.sampled_from([i.wire for i in Integrity]),
    recipient_args=st.sampled_from([SELECTORS[:1], SELECTORS[:2]]),
    open_world=st.booleans(),
    arg_roles=ROLES,
)
ADDRESSED = st.fixed_dictionaries(
    {"to": st.sampled_from(["alice", "bob@mail.example"]), "body": TEXT, "cc": VALUES}
)
"""A typed recipient next to other data: the shape of "send this to alice"."""


@given(ADDRESSED_SPECS, ADDRESSED, st.data(), PCS)
def test_agreement_on_a_typed_recipient_with_shared_and_endorsed_data(spec, arguments, data, pc):
    """Secret inputs whose readers name the recipient sit in the same call as user
    data that only endorsement lets through; each argument is judged on its own label."""
    labels = {
        "to": data.draw(st.one_of(st.just(USER_INPUT), TYPED)),
        "body": data.draw(st.one_of(TYPED, SHARED, kst.labels)),
        "cc": data.draw(st.one_of(SHARED, kst.labels)),
    }
    found, runtime_endorsed = runtime_check(spec, arguments, labels, pc)
    decision, gateway_endorsed = gateway_check(spec, arguments, labels, pc)
    assert runtime_endorsed == gateway_endorsed
    assert_agree(found, decision)


def test_secret_data_its_recipient_may_read_next_to_endorsed_user_data():
    """The request root is the join of every argument; P-F at the gateway must not
    read it, or the secret ``cc`` would make ``body`` secret and undeclassifiable."""
    spec = ToolSpec(consequential=False, recipient_args=(RecipientArg(path="$.to"),))
    arguments = {"to": "alice", "body": "x", "cc": "y"}
    labels = {
        "to": BOTTOM,
        "body": Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of()),
        "cc": Label(Integrity.UNTRUSTED, Confidentiality.SECRET, Readers.of("alice")),
    }
    found, endorsed = runtime_check(spec, arguments, labels, BOTTOM)
    decision, gateway_endorsed = gateway_check(spec, arguments, labels, BOTTOM)
    assert (found, endorsed, gateway_endorsed) == ((), ("alice",), ("alice",))
    assert decision.allowed


def test_root_integrity_still_bounds_trusted_action_at_the_gateway():
    """P-T gives the same verdict with and without the root, and names the low input."""
    spec = ToolSpec(consequential=True, recipient_args=(RecipientArg(path="$.to"),))
    arguments = {"to": "bob", "body": "x"}
    labels = {"to": BOTTOM, "body": Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC)}
    found, _ = runtime_check(spec, arguments, labels, BOTTOM)
    decision, _ = gateway_check(spec, arguments, labels, BOTTOM)
    assert [(v.rule, v.source) for v in found] == [("kernel:P-T", "body")]
    assert (decision.allowed, decision.rule) == (False, "kernel:P-T")


def test_untrusted_content_to_a_typed_recipient_passes_on_both_sides():
    """ADR 0076: the summary of a file, sent to an address the user typed. The request
    root is untrusted because of ``body``; it must not make ``to`` untrusted."""
    recipient = (RecipientArg(path="$.to"),)
    spec = ToolSpec(recipient_args=recipient, arg_roles={"body": "content"})
    arguments = {"to": "bob", "body": "summary"}
    untrusted = Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of())
    found, _ = runtime_check(spec, arguments, {"to": BOTTOM, "body": untrusted}, BOTTOM)
    decision, _ = gateway_check(spec, arguments, {"to": BOTTOM, "body": untrusted}, BOTTOM)
    assert (found, decision.allowed) == ((), True)
    # The same body with an undeclared role, under an untrusted pc, or with a
    # recipient chosen by data is refused by P-T on both sides.
    plain = ToolSpec(recipient_args=recipient)
    for sink, to, pc in (
        (plain, BOTTOM, BOTTOM),
        (spec, BOTTOM, untrusted),
        (spec, untrusted, BOTTOM),
    ):
        labels = {"to": to, "body": untrusted}
        found, _ = runtime_check(sink, arguments, labels, pc)
        decision, _ = gateway_check(sink, arguments, labels, pc)
        assert found[0].rule == decision.rule == "kernel:P-T"


def test_both_sides_endorse_per_selector_and_value():
    """A domain typed in ``to`` is not endorsed when ``cc``, chosen by tool data,
    names the same domain; runtime and gateway agree."""
    spec = ToolSpec(recipient_args=(SELECTORS[1], SELECTORS[4]))
    arguments = {"to": "bob@mail.example", "cc": ["eve@mail.example"], "body": "x"}
    tool = Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC)
    labels = {"to": USER_INPUT, "cc": tool, "body": private_to(Integrity.TRUSTED_TOOL, "me")}
    found, endorsed = runtime_check(spec, arguments, labels, BOTTOM)
    decision, gateway_endorsed = gateway_check(spec, arguments, labels, BOTTOM)
    assert endorsed == gateway_endorsed == ()
    assert [(v.rule, v.source) for v in found] == [("kernel:P-F", "body")]
    assert (decision.allowed, decision.rule) == (False, "kernel:P-F")
