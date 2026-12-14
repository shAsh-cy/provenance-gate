"""Declassification to recipients the user named (ADR 0063): kernel and engine.

Properties: the kernel endorses a recipient only when ``pc`` and the label of
the argument it was read from are ``trusted_user`` (checked against the
independent statement in ``provgate.invariants``); without such a recipient,
decisions are those of the kernel without declassification; P-F with
endorsed recipients matches its restatement; mode B ignores endorsement; the
decision cache keys on the endorsed recipients.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st
from provgate.config import PolicyConfig, RecipientArg, ToolSpec
from provgate.errors import ErrorCode
from provgate.invariants import (
    RecipientSource,
    SinkCall,
    endorsement_justified,
    permitted_flow_holds,
)
from provgate.labels import (
    BOTTOM,
    Confidentiality,
    Integrity,
    Label,
    Readers,
    private_to,
)
from provgate.policy.cedar import CedarLayer, load_policies
from provgate.policy.engine import PolicyEngineImpl
from provgate.policy.kernel import (
    UNPARSED_RECIPIENT,
    CompiledSink,
    Kernel,
    check_permitted_flow,
    compile_sink,
    declassifications,
    endorsed_recipients,
    extract_recipients,
)
from provgate.ports import ArgLabel, PolicyRequest
from provgate.testing import PRINCIPALS, labels

POLICIES = load_policies(Path(__file__).resolve().parents[3] / "policies")
SELECTORS = (
    RecipientArg(path="$['to']"),
    RecipientArg(path="$['url']", extract="url_host"),
    RecipientArg(path="$.cc", extract="email_domain"),
    RecipientArg(path="$.cc[0]"),
)
specs = st.builds(
    ToolSpec,
    consequential=st.booleans(),
    required_integrity=st.sampled_from(["trusted_user", "trusted_tool", "untrusted"]),
    recipient_args=st.lists(st.sampled_from(SELECTORS), unique=True, max_size=3).map(tuple),
    open_world=st.booleans(),
)
arguments = st.fixed_dictionaries(
    {},
    optional={
        "to": st.one_of(
            st.sampled_from(PRINCIPALS),
            st.lists(st.sampled_from(PRINCIPALS), min_size=1, max_size=3),
            st.integers(0, 3),
        ),
        "url": st.sampled_from(["https://bank.example/pay", "not a url", "https://evil.test"]),
        "cc": st.one_of(
            st.sampled_from(["ann@mail.example", "x@bank.example", "nobody"]),
            st.lists(st.sampled_from(["alice", "bob@mail.example"]), max_size=2),
        ),
        "body": st.text(max_size=5),
    },
)
SEND = ToolSpec(recipient_args=(RecipientArg(path="$.to"),))
MAIL = ToolSpec(
    recipient_args=(
        RecipientArg(path="$.to"),
        RecipientArg(path="$.cc", extract="email_domain"),
        RecipientArg(path="$.url", extract="url_host"),
    )
)
USER_DATA = private_to(Integrity.TRUSTED_TOOL, "me")
TOOL_TEXT = Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC)


def arg_labels(values: dict[str, Label]) -> tuple[ArgLabel, ...]:
    return tuple(ArgLabel(f"$['{k}']", v) for k, v in sorted(values.items()))


def request(
    spec: ToolSpec,
    arguments: dict[str, object],
    values: dict[str, Label],
    pc: Label = BOTTOM,
) -> PolicyRequest:
    sink = compile_sink(spec)
    args = arg_labels(values)
    return PolicyRequest(
        "mail",
        "send",
        spec,
        args,
        pc,
        extract_recipients(sink, arguments),  # type: ignore[arg-type]
        "user",
        endorsed_recipients(sink, arguments, args, pc),  # type: ignore[arg-type]
    )


def sources(sink: CompiledSink, arguments: dict[str, object], values: dict[str, Label]) -> list:
    """Every recipient a selector reads, with the label of its argument (restated)."""
    out = []
    for selector in sink.recipients:
        head = selector.path[0] if selector.path else None
        label = values.get(head) if isinstance(head, str) else None
        if label is None:
            continue
        single = replace(sink, recipients=(selector,))
        for recipient in extract_recipients(single, arguments):  # type: ignore[arg-type]
            out.append(RecipientSource(recipient, label))
    return out


@st.composite
def calls(draw: st.DrawFn) -> tuple[ToolSpec, dict[str, object], dict[str, Label], Label]:
    spec = draw(specs)
    args = draw(arguments)
    trusted = st.builds(
        Label, st.just(Integrity.TRUSTED_USER), st.sampled_from(list(Confidentiality))
    )
    either = st.one_of(labels, trusted)
    values = {name: draw(either) for name in args}
    return spec, args, values, draw(either)


# ---- examples -------------------------------------------------------------------------


def test_a_recipient_the_user_typed_may_receive_user_data() -> None:
    call = request(SEND, {"to": "bob", "body": "x"}, {"to": BOTTOM, "body": USER_DATA})
    assert call.endorsed_recipients == ("bob",)
    assert Kernel("A").check(call).allowed
    (found,) = declassifications(call, "pc")
    assert found.recipient == "bob"
    assert found.inputs == (("arg $['body']", USER_DATA),)


def test_a_recipient_from_tool_data_is_not_endorsed() -> None:
    call = request(SEND, {"to": "bob", "body": "x"}, {"to": TOOL_TEXT, "body": USER_DATA})
    assert call.endorsed_recipients == ()
    assert Kernel("A").check(call).code == ErrorCode.DENIED_FLOW


def test_a_recipient_chosen_under_a_lower_pc_is_not_endorsed() -> None:
    pc = Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC)
    call = request(SEND, {"to": "bob"}, {"to": BOTTOM}, pc)
    assert call.endorsed_recipients == ()


def test_a_recipient_joined_with_untrusted_text_is_not_endorsed() -> None:
    joined = BOTTOM.join(Label(Integrity.UNTRUSTED, Confidentiality.PUBLIC))
    call = request(SEND, {"to": "bob"}, {"to": joined})
    assert call.endorsed_recipients == ()


def test_extracted_host_and_domain_of_a_typed_value_are_endorsed() -> None:
    args = {"to": "bob", "cc": "ann@mail.example", "url": "https://bank.example/x"}
    call = request(MAIL, args, dict.fromkeys(args, BOTTOM))
    assert call.endorsed_recipients == ("bank.example", "bob", "mail.example")


def test_a_typed_domain_does_not_endorse_the_same_domain_read_from_tool_data() -> None:
    """Endorsement is per selector and value: ``to`` typed by the user names
    mail.example, but ``cc`` chosen by tool data names it too, so the call sends
    user data to a mail.example address the user did not type."""
    spec = ToolSpec(
        recipient_args=(
            RecipientArg(path="$.to", extract="email_domain"),
            RecipientArg(path="$.cc", extract="email_domain"),
        )
    )
    args = {"to": "bob@mail.example", "cc": "eve@mail.example", "body": "x"}
    values = {"to": BOTTOM, "cc": TOOL_TEXT, "body": USER_DATA}
    call = request(spec, args, values)
    assert call.recipients == ("mail.example",)
    assert call.endorsed_recipients == ()
    assert Kernel("A").check(call).code == ErrorCode.DENIED_FLOW
    typed = request(spec, args, {**values, "cc": BOTTOM})
    assert typed.endorsed_recipients == ("mail.example",)
    assert Kernel("A").check(typed).allowed


def test_the_unparsed_recipient_is_never_endorsed() -> None:
    call = request(MAIL, {"to": 7, "cc": "no-at"}, {"to": BOTTOM, "cc": BOTTOM})
    assert UNPARSED_RECIPIENT in call.recipients
    assert call.endorsed_recipients == ()
    assert not Kernel("A").check(replace(call, arg_labels=arg_labels({"b": USER_DATA}))).allowed


def test_secret_data_is_never_declassified() -> None:
    secret = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers(frozenset()))
    call = request(SEND, {"to": "bob", "body": "x"}, {"to": BOTTOM, "body": secret})
    assert call.endorsed_recipients == ("bob",)
    decision = Kernel("A").check(call)
    assert decision.code == ErrorCode.DENIED_FLOW
    assert [s.source for s in decision.path] == ["arg $['body']"]
    assert declassifications(call, "pc") == ()


def test_open_world_sinks_without_a_recipient_are_unchanged() -> None:
    post = ToolSpec(open_world=True)
    call = request(post, {"body": "x"}, {"body": USER_DATA})
    call = replace(call, endorsed_recipients=("bob",))
    assert Kernel("A").check(call).code == ErrorCode.DENIED_FLOW


def test_mode_b_ignores_endorsed_recipients() -> None:
    call = request(SEND, {"to": "bob", "body": "x"}, {"to": BOTTOM, "body": USER_DATA})
    assert Kernel("B").check(call).code == ErrorCode.DENIED_FLOW
    assert declassifications(call, "context") == ()


def test_no_declassification_record_when_readers_already_allow() -> None:
    shared = private_to(Integrity.TRUSTED_TOOL, "bob")
    call = request(SEND, {"to": "bob", "body": "x"}, {"to": BOTTOM, "body": shared})
    assert call.endorsed_recipients == ("bob",)
    assert declassifications(call, "pc") == ()


def test_engine_cache_keys_on_endorsed_recipients() -> None:
    engine = PolicyEngineImpl(Kernel("A"), CedarLayer(POLICIES, "A"), PolicyConfig())
    call = request(SEND, {"to": "bob", "body": "x"}, {"to": BOTTOM, "body": USER_DATA})
    assert engine.decide(call).allowed
    assert not engine.decide(replace(call, endorsed_recipients=())).allowed


# ---- properties -----------------------------------------------------------------------


@given(calls())
def test_endorsement_needs_trusted_user_recipient_and_pc(case) -> None:
    spec, args, values, pc = case
    sink = compile_sink(spec)
    endorsed = endorsed_recipients(sink, args, arg_labels(values), pc)
    assert endorsement_justified(pc, sources(sink, args, values), endorsed)
    if pc.integrity < Integrity.TRUSTED_USER:
        assert endorsed == ()
    assert set(endorsed) <= set(extract_recipients(sink, args))


@given(calls())
def test_without_trusted_user_recipients_decisions_are_unchanged(case) -> None:
    spec, args, values, pc = case
    call = request(spec, args, values, pc)
    before = replace(call, endorsed_recipients=())
    if not call.endorsed_recipients:
        assert Kernel("A").check(call) == Kernel("A").check(before)
    assert Kernel("B").check(call) == Kernel("B").check(before)


@given(calls(), st.frozensets(st.sampled_from(PRINCIPALS)))
def test_permitted_flow_with_endorsement_matches_restatement(case, extra) -> None:
    spec, args, values, pc = case
    call = request(spec, args, values, pc)
    call = replace(call, endorsed_recipients=tuple(sorted(set(call.endorsed_recipients) | extra)))
    anyone = spec.open_world and not call.recipients
    restated = SinkCall(
        consequential=False,
        required_integrity=Integrity.UNTRUSTED,
        arg_labels=tuple(a.label for a in call.arg_labels),
        control_label=pc,
        recipients=None if anyone else frozenset(call.recipients),
        endorsed=frozenset(call.endorsed_recipients),
    )
    decision = check_permitted_flow(compile_sink(spec), call, "pc")
    assert decision.allowed == permitted_flow_holds(restated)
    for found in declassifications(call, "pc"):
        assert found.recipient in call.recipients
        assert found.recipient in call.endorsed_recipients
        assert all(label.confidentiality < Confidentiality.SECRET for _, label in found.inputs)
