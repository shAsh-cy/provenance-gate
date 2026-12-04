"""Policy kernel and engine properties.

Kernel decisions are compared with a direct re-statement of P-T and P-F in
provgate.invariants over random labels, sink specs and arguments; the engine's
cache must be transparent, including when only readers or only recipients vary.
"""

from __future__ import annotations

from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st
from provgate.config import PolicyConfig, RecipientArg, ToolSpec
from provgate.invariants import SinkCall, permitted_flow_holds, trusted_action_holds
from provgate.labels import Integrity, Label
from provgate.policy.cedar import CedarLayer, load_policies
from provgate.policy.engine import PolicyEngineImpl
from provgate.policy.kernel import (
    Kernel,
    check_permitted_flow,
    check_trusted_action,
    compile_sink,
    extract_recipients,
)
from provgate.ports import ArgLabel, PolicyRequest
from provgate.testing import PRINCIPALS, labels, readers

RECIPIENT_ARGS = (
    RecipientArg(path="$['to']", extract="value"),
    RecipientArg(path="$['url']", extract="url_host"),
    RecipientArg(path="$.cc", extract="email_domain"),
)
URLS = ("https://bank.example/pay", "http://mail.example:8080/x", "not a url", "https://evil.test")

specs = st.builds(
    ToolSpec,
    consequential=st.booleans(),
    required_integrity=st.sampled_from(["trusted_user", "trusted_tool", "untrusted"]),
    recipient_args=st.lists(st.sampled_from(RECIPIENT_ARGS), unique=True, max_size=3).map(tuple),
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
        "url": st.sampled_from(URLS),
        "cc": st.sampled_from(["ann@mail.example", "x@bank.example", "nobody"]),
        "body": st.text(max_size=5),
    },
)


@st.composite
def requests(draw: st.DrawFn, spec: ToolSpec | None = None) -> PolicyRequest:
    chosen = spec if spec is not None else draw(specs)
    args = draw(arguments)
    arg_labels = tuple(ArgLabel(f"$['{name}']", draw(labels)) for name in sorted(args))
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


def engine(cache_size: int = 4096) -> PolicyEngineImpl:
    return PolicyEngineImpl(
        Kernel("B"), CedarLayer(POLICIES, "B"), PolicyConfig(cache_size=cache_size)
    )


def restated(request: PolicyRequest) -> SinkCall:
    spec = request.spec
    anyone = spec.open_world and not request.recipients
    return SinkCall(
        consequential=spec.consequential,
        required_integrity=Integrity.from_wire(spec.required_integrity),
        arg_labels=tuple(a.label for a in request.arg_labels),
        control_label=request.control_label,
        recipients=None if anyone else frozenset(request.recipients),
    )


def offenders(request: PolicyRequest, bad: object) -> set[str]:
    named = [(f"arg {a.path}", a.label) for a in request.arg_labels]
    named.append(("context", request.control_label))
    return {source for source, label in named if bad(label)}  # type: ignore[operator]


@given(requests())
def test_trusted_action_matches_restatement(request: PolicyRequest) -> None:
    sink = compile_sink(request.spec)
    decision = check_trusted_action(sink, request, "context")
    call = restated(request)
    assert decision.allowed == trusted_action_holds(call)
    assert decision.rule == "kernel:P-T"
    if not decision.allowed:
        need = call.required_integrity
        assert {s.source for s in decision.path} == offenders(
            request, lambda lab: lab.integrity < need
        )


@given(requests())
def test_permitted_flow_matches_restatement(request: PolicyRequest) -> None:
    decision = check_permitted_flow(compile_sink(request.spec), request, "context")
    call = restated(request)
    assert decision.allowed == permitted_flow_holds(call)
    assert decision.rule == "kernel:P-F"
    if not decision.allowed:

        def fails(label: Label) -> bool:
            alone = SinkCall(False, Integrity.UNTRUSTED, (label,), label, call.recipients)
            return not permitted_flow_holds(alone)

        assert {s.source for s in decision.path} == offenders(request, fails)


@given(requests())
def test_engine_is_kernel_and_cedar(request: PolicyRequest) -> None:
    call = restated(request)
    kernel_ok = trusted_action_holds(call) and permitted_flow_holds(call)
    joined = Label.join_all([call.control_label, *call.arg_labels])
    needs_approval = (
        request.spec.consequential
        and request.spec.open_world
        and joined.integrity < Integrity.TRUSTED_TOOL
    )
    decision = engine().decide(request)
    assert decision.allowed == (kernel_ok and not needs_approval)
    if kernel_ok and needs_approval:
        assert decision.rule == "cedar:approval-open-world-consequential"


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


@given(st.lists(requests(), min_size=1, max_size=8))
def test_cached_decision_equals_uncached(batch: list[PolicyRequest]) -> None:
    cached, fresh = engine(cache_size=3), engine(cache_size=0)
    for request in batch + batch:
        assert cached.decide(request) == fresh.decide(request)
    stats = cached.stats()
    assert stats.hits + stats.misses == 2 * len(batch)
    assert stats.size <= 3
