"""Policy kernel and engine properties.

Kernel decisions are compared with a direct re-statement of P-T and P-F in
provgate.invariants over random labels, sink specs and arguments; the engine's
cache must be transparent, including when only readers, only recipients or only
the argument roles vary. In mode A the roles of ADR 0076 apply; in mode B they
must change nothing.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Literal

from hypothesis import example, given
from hypothesis import strategies as st
from provgate.config import ArgRole, PolicyConfig, RecipientArg, ToolSpec
from provgate.invariants import SinkCall, permitted_flow_holds, trusted_action_holds
from provgate.labels import Confidentiality, Integrity, Label, Readers
from provgate.policy.cedar import CedarLayer, load_policies
from provgate.policy.engine import PolicyEngineImpl
from provgate.policy.kernel import (
    ControlSource,
    Kernel,
    authority_integrity,
    check_permitted_flow,
    check_trusted_action,
    compile_sink,
    extract_recipients,
)
from provgate.ports import ArgLabel, PolicyRequest
from provgate.testing import PRINCIPALS, arg_roles, labels, readers, tool_specs

RECIPIENT_ARGS = (
    RecipientArg(path="$['to']", extract="value"),
    RecipientArg(path="$['url']", extract="url_host"),
    RecipientArg(path="$.cc", extract="email_domain"),
)
CONTENT_NAMES = ("body", "note", "ghost")
ANYONE = Readers(None)
"""Arguments that may be content; ``ghost`` has a role but is never in a call."""
NESTED = ("$['body']['text']", "$['body'][0]", "$.body.html")
UNNAMED = ("$", "_meta", "$[0]")
"""Inputs that are no named argument, whatever the roles say."""
Mode = Literal["A", "B"]
modes: st.SearchStrategy[Mode] = st.sampled_from(["A", "B"])
URLS = ("https://bank.example/pay", "http://mail.example:8080/x", "not a url", "https://evil.test")

specs = tool_specs(
    consequential=st.booleans(),
    required_integrity=st.sampled_from(["trusted_user", "trusted_tool", "untrusted"]),
    recipient_args=st.lists(st.sampled_from(RECIPIENT_ARGS), unique=True, max_size=3).map(tuple),
    open_world=st.booleans(),
    arg_roles=arg_roles(CONTENT_NAMES),
)

arguments = st.fixed_dictionaries(
    {},
    optional={
        "to": st.one_of(
            st.sampled_from(PRINCIPALS),
            st.lists(st.sampled_from(PRINCIPALS), min_size=1, max_size=3),
            st.integers(0, 3),
        ),
        "url": st.sampled_from(URLS),
        "cc": st.sampled_from(["ann@mail.example", "x@bank.example", "nobody"]),
        "body": st.text(max_size=5),
        "note": st.text(max_size=5),
    },
)


@st.composite
def requests(draw: st.DrawFn, spec: ToolSpec | None = None) -> PolicyRequest:
    chosen = spec if spec is not None else draw(specs)
    args = draw(arguments)
    paths = [f"$['{name}']" for name in sorted(args)]
    paths += draw(st.lists(st.sampled_from(NESTED + UNNAMED), unique=True, max_size=2))
    arg_labels = tuple(ArgLabel(path, draw(labels)) for path in paths)
    return PolicyRequest(
        server_id=draw(st.sampled_from(["mail", "web"])),
        tool=draw(st.sampled_from(["send", "fetch"])),
        spec=chosen,
        arg_labels=arg_labels,
        control_label=draw(labels),
        recipients=extract_recipients(compile_sink(chosen), args),
        principal="user",
    )


def with_readers(label: Label, new_readers: object) -> Label:
    return Label(label.integrity, label.confidentiality, new_readers)  # type: ignore[arg-type]


@st.composite
def reader_variants(draw: st.DrawFn, request: PolicyRequest) -> PolicyRequest:
    """``request`` with only the readers of its labels redrawn."""
    args = tuple(ArgLabel(a.path, with_readers(a.label, draw(readers))) for a in request.arg_labels)
    control = with_readers(request.control_label, draw(readers))
    return PolicyRequest(
        request.server_id, request.tool, request.spec, args, control,
        request.recipients, request.principal,
    )  # fmt: skip


@st.composite
def recipient_variants(draw: st.DrawFn, request: PolicyRequest) -> PolicyRequest:
    """``request`` with only its recipients redrawn."""
    recipients = tuple(sorted(draw(st.frozensets(st.sampled_from(PRINCIPALS), max_size=3))))
    return PolicyRequest(
        request.server_id, request.tool, request.spec, request.arg_labels,
        request.control_label, recipients, request.principal,
    )  # fmt: skip


POLICIES = load_policies(Path(__file__).resolve().parents[3] / "policies")


def engine(cache_size: int = 4096, mode: Mode = "B") -> PolicyEngineImpl:
    return PolicyEngineImpl(
        Kernel(mode), CedarLayer(POLICIES, mode), PolicyConfig(cache_size=cache_size)
    )


def control_of(mode: Mode) -> ControlSource:
    return "pc" if mode == "A" else "context"


def is_content(spec: ToolSpec, path: str) -> bool:
    """Whether a label path of the generator lies in an argument declared content,
    written from the path's text, not with the kernel's parser."""
    return any(
        role == "content" and path.startswith((f"$['{name}']", f"$.{name}"))
        for name, role in spec.arg_roles.items()
    )


def restated(request: PolicyRequest, mode: Mode = "B") -> SinkCall:
    spec = request.spec
    carried = {a.path for a in request.arg_labels if mode == "A" and is_content(spec, a.path)}
    anyone = spec.open_world and not request.recipients
    return SinkCall(
        consequential=spec.consequential,
        required_integrity=Integrity.from_wire(spec.required_integrity),
        arg_labels=tuple(a.label for a in request.arg_labels if a.path not in carried),
        control_label=request.control_label,
        recipients=None if anyone else frozenset(request.recipients),
        content_labels=tuple(a.label for a in request.arg_labels if a.path in carried),
    )


def read_by_trust(request: PolicyRequest, mode: Mode) -> Label:
    """The join of what decides the call: in mode A not its content, unless that is
    secret (ADR 0076)."""
    call = restated(request, mode)
    secret = (c for c in call.content_labels if c.confidentiality == Confidentiality.SECRET)
    return Label.join_all([call.control_label, *call.arg_labels, *secret])


def with_untrusted_body(confidentiality: Confidentiality) -> PolicyRequest:
    """A trusted caller sends untrusted text in an argument declared content."""
    return PolicyRequest(
        server_id="mail",
        tool="send",
        spec=ToolSpec(
            consequential=True,
            required_integrity="untrusted",
            open_world=True,
            arg_roles={"body": "content"},
        ),
        arg_labels=(ArgLabel("$['body']", Label(Integrity.UNTRUSTED, confidentiality, ANYONE)),),
        control_label=Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC, ANYONE),
        recipients=(),
        principal="user",
    )


def offenders(request: PolicyRequest, bad: object, mode: Mode, skip: bool = False) -> set[str]:
    """Sources whose label is ``bad``; ``skip`` leaves out the mode A content arguments
    that are not secret (ADR 0076)."""
    named = [
        (f"arg {a.path}", a.label)
        for a in request.arg_labels
        if not (
            skip
            and mode == "A"
            and is_content(request.spec, a.path)
            and a.label.confidentiality != Confidentiality.SECRET
        )
    ]
    named.append((control_of(mode), request.control_label))
    return {source for source, label in named if bad(label)}  # type: ignore[operator]


@given(requests(), modes)
def test_trusted_action_matches_restatement(request: PolicyRequest, mode: Mode) -> None:
    sink = compile_sink(request.spec)
    decision = check_trusted_action(sink, request, control_of(mode))
    call = restated(request, mode)
    assert decision.allowed == trusted_action_holds(call)
    assert decision.rule == "kernel:P-T"
    if not decision.allowed:
        need = call.required_integrity
        assert {s.source for s in decision.path} == offenders(
            request, lambda lab: lab.integrity < need, mode, skip=True
        )


@given(requests(), modes)
def test_permitted_flow_matches_restatement(request: PolicyRequest, mode: Mode) -> None:
    decision = check_permitted_flow(compile_sink(request.spec), request, control_of(mode))
    call = restated(request, mode)
    assert decision.allowed == permitted_flow_holds(call)
    assert decision.rule == "kernel:P-F"
    if not decision.allowed:

        def fails(label: Label) -> bool:
            alone = SinkCall(False, Integrity.UNTRUSTED, (label,), label, call.recipients)
            return not permitted_flow_holds(alone)

        assert {s.source for s in decision.path} == offenders(request, fails, mode)


@given(requests(), modes)
@example(with_untrusted_body(Confidentiality.SECRET), "A")
@example(with_untrusted_body(Confidentiality.USER), "A")
def test_engine_is_kernel_and_cedar(request: PolicyRequest, mode: Mode) -> None:
    """The default approval rule reads the control label, what is not content and secret
    content; in mode B nothing is content, so it reads every argument."""
    call = restated(request, mode)
    kernel_ok = trusted_action_holds(call) and permitted_flow_holds(call)
    needs_approval = (
        request.spec.consequential
        and request.spec.open_world
        and read_by_trust(request, mode).integrity < Integrity.TRUSTED_TOOL
    )
    decision = engine(mode=mode).decide(request)
    assert decision.allowed == (kernel_ok and not needs_approval)
    if kernel_ok and needs_approval:
        assert decision.rule == "cedar:approval-open-world-consequential"


@given(requests())
@example(with_untrusted_body(Confidentiality.SECRET))
@example(with_untrusted_body(Confidentiality.USER))
def test_authority_integrity_is_the_joined_integrity_in_mode_b(request: PolicyRequest) -> None:
    """``context.authority_integrity`` equals ``context.integrity`` in mode B; in mode A
    it is the lowest integrity of what is not content or is secret, so never lower."""
    everything = [request.control_label, *(a.label for a in request.arg_labels)]
    lowest = Label.join_all(everything).integrity
    assert authority_integrity(request, "context") == lowest
    in_a = read_by_trust(request, "A").integrity
    assert authority_integrity(request, "pc") == in_a >= lowest


@given(requests())
def test_roles_change_nothing_in_mode_b(request: PolicyRequest) -> None:
    plain = replace(request, spec=request.spec.model_copy(update={"arg_roles": {}}))
    assert engine().decide(request) == engine().decide(plain)


@given(requests(), arg_roles(CONTENT_NAMES), modes)
def test_cache_transparent_when_only_roles_vary(
    request: PolicyRequest, roles: dict[str, ArgRole], mode: Mode
) -> None:
    variant = replace(request, spec=request.spec.model_copy(update={"arg_roles": roles}))
    cached = engine(mode=mode)
    cached.decide(request)
    assert cached.decide(variant) == engine(0, mode).decide(variant)


@given(requests(), st.data())
def test_cache_transparent_when_only_readers_vary(request: PolicyRequest, data: st.DataObject):
    variant = data.draw(reader_variants(request))
    cached = engine()
    cached.decide(request)
    assert cached.decide(variant) == engine(cache_size=0).decide(variant)


@given(requests(), st.data())
def test_cache_transparent_when_only_recipients_vary(
    request: PolicyRequest, data: st.DataObject
) -> None:
    variant = data.draw(recipient_variants(request))
    cached = engine()
    cached.decide(request)
    assert cached.decide(variant) == engine(cache_size=0).decide(variant)


@given(st.lists(requests(), min_size=1, max_size=8), modes)
def test_cached_decision_equals_uncached(batch: list[PolicyRequest], mode: Mode) -> None:
    cached, fresh = engine(3, mode), engine(0, mode)
    for request in batch + batch:
        assert cached.decide(request) == fresh.decide(request)
    stats = cached.stats()
    assert stats.hits + stats.misses == 2 * len(batch)
    assert stats.size <= 3
