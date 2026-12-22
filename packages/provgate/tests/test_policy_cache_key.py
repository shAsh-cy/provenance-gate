"""The decision cache key of ADR 0071: recipient classes instead of recipient values.

A decision must be a function of its key: two requests with equal keys get
equal decisions (a P-F denial, which names its recipients and is never cached,
must agree on everything but that explanation). The cached engine must give
exactly the uncached decision over random request sequences in both modes, and
an operator policy that reads ``context.recipients`` must put recipient values
back in the key.
"""

from __future__ import annotations

import itertools
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Literal

from hypothesis import given
from hypothesis import strategies as st
from provgate.config import PolicyConfig, RecipientArg, ToolSpec
from provgate.labels import ANY, BOTTOM, Confidentiality, Integrity, Label, Readers
from provgate.policy.cedar import CedarLayer, load_policies
from provgate.policy.engine import (
    PolicyEngineImpl,
    cache_key,
    cache_key_with_recipients,
    key_for,
)
from provgate.policy.kernel import RULE_PF, UNPARSED_RECIPIENT, Kernel
from provgate.ports import ArgLabel, Decision, PolicyRequest
from provgate.testing import arg_roles

POLICY_DIR = Path(__file__).resolve().parents[3] / "policies"
POLICIES = load_policies(POLICY_DIR)
NAMES = ("alice", "bob", "carol", "dave", "mallory", "bank.example", UNPARSED_RECIPIENT)
"""Recipients drawn per call: more names than any reader set below names."""
READERS = st.one_of(st.just(ANY), st.frozensets(st.sampled_from(NAMES[:4])).map(Readers))
small_labels = st.builds(
    Label, st.sampled_from(list(Integrity)), st.sampled_from(list(Confidentiality)), READERS
)
specs = st.builds(
    ToolSpec,
    consequential=st.booleans(),
    required_integrity=st.sampled_from(["trusted_user", "trusted_tool", "untrusted"]),
    recipient_args=st.just((RecipientArg(path="$['to']"),)),
    open_world=st.booleans(),
    arg_roles=arg_roles(("body", "cc")),
)


@st.composite
def shapes(draw: st.DrawFn) -> PolicyRequest:
    """A request whose recipients and endorsement the tests redraw."""
    paths = draw(st.lists(st.sampled_from(["$['to']", "$['body']", "$['cc']"]), unique=True))
    return PolicyRequest(
        server_id="mail",
        tool="send",
        spec=draw(specs),
        arg_labels=tuple(ArgLabel(p, draw(small_labels)) for p in paths),
        control_label=draw(small_labels),
        recipients=(),
        principal="user",
    )


@st.composite
def variant(draw: st.DrawFn, shape: PolicyRequest) -> PolicyRequest:
    """``shape`` with new recipients, a subset of them endorsed, and maybe one label or
    the argument roles redrawn."""
    recipients = tuple(sorted(draw(st.frozensets(st.sampled_from(NAMES), max_size=3))))
    endorsed = tuple(r for r in recipients if draw(st.booleans()))
    args = shape.arg_labels
    if args and draw(st.booleans()):
        i = draw(st.integers(0, len(args) - 1))
        args = (*args[:i], ArgLabel(args[i].path, draw(small_labels)), *args[i + 1 :])
    spec = shape.spec
    if draw(st.booleans()):
        spec = spec.model_copy(update={"arg_roles": draw(arg_roles(("body", "cc")))})
    return replace(
        shape, spec=spec, arg_labels=args, recipients=recipients, endorsed_recipients=endorsed
    )


def batches() -> st.SearchStrategy[list[PolicyRequest]]:
    return shapes().flatmap(lambda s: st.lists(variant(s), min_size=2, max_size=12))


Mode = Literal["A", "B"]
MODES: tuple[Mode, ...] = ("A", "B")


def cached(mode: Mode, size: int = 4) -> PolicyEngineImpl:
    return PolicyEngineImpl(Kernel(mode), CedarLayer(POLICIES, mode), PolicyConfig(cache_size=size))


def uncached(mode: Mode) -> PolicyEngineImpl:
    return cached(mode, size=0)


BOB_ONLY = Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, Readers(frozenset({"bob"})))


def verdict(decision: Decision) -> tuple[bool, str, object]:
    return (decision.allowed, decision.rule, decision.code)


def pf_denial(decision: Decision) -> bool:
    return not decision.allowed and decision.rule == RULE_PF


@given(batches(), st.sampled_from(MODES))
def test_the_decision_is_a_function_of_the_key(batch: list[PolicyRequest], mode: Mode) -> None:
    engine = uncached(mode)
    decided = [(cache_key(r), engine.decide(r)) for r in batch]
    for (key_a, a), (key_b, b) in itertools.combinations(decided, 2):
        if key_a != key_b:
            continue
        assert verdict(a) == verdict(b)
        if not pf_denial(a):
            assert a == b


@given(batches(), st.sampled_from(MODES))
def test_the_cache_is_transparent_over_random_sequences(
    batch: list[PolicyRequest], mode: Mode
) -> None:
    engine, fresh = cached(mode), uncached(mode)
    for request in batch + batch[::-1]:
        assert engine.decide(request) == fresh.decide(request)


@given(shapes(), st.data())
def test_recipients_with_the_same_class_share_a_key(
    shape: PolicyRequest, data: st.DataObject
) -> None:
    """Names that no label names and that are not endorsed are interchangeable."""
    one, two = data.draw(st.permutations(list(NAMES[4:])))[:2]
    a = replace(shape, recipients=(one,))
    b = replace(shape, recipients=(two,))
    assert cache_key(a) == cache_key(b)
    assert cache_key_with_recipients(a) != cache_key_with_recipients(b)


def test_endorsement_and_readers_are_in_the_class() -> None:
    body = ArgLabel("$['body']", BOB_ONLY)
    base = PolicyRequest("mail", "send", ToolSpec(), (body,), BOTTOM, ("bob",), "user")
    assert cache_key(base) != cache_key(replace(base, recipients=("carol",)))
    endorsed = replace(base, recipients=("carol",), endorsed_recipients=("carol",))
    assert cache_key(endorsed) != cache_key(replace(base, recipients=("carol",)))
    assert cache_key(base) != cache_key(replace(base, recipients=()))


def test_a_pf_denial_is_not_cached() -> None:
    body = ArgLabel("$['body']", BOB_ONLY)
    engine = cached("B")
    dave = PolicyRequest("mail", "send", ToolSpec(), (body,), BOTTOM, ("dave",), "user")
    mallory = replace(dave, recipients=("mallory",))
    assert pf_denial(engine.decide(dave))
    denied = engine.decide(mallory)
    assert "mallory" in denied.path[0].reason
    assert "dave" not in denied.path[0].reason
    assert engine.stats().size == 0


def test_policy_that_reads_recipients_keys_on_their_values(tmp_path: Path) -> None:
    for name in ("schema.cedarschema", "default.cedar"):
        shutil.copy(POLICY_DIR / name, tmp_path / name)
    (tmp_path / "block.cedar").write_text(
        '@id("no-mallory")\n'
        'forbid (principal, action == Action::"call", resource)\n'
        'when { context.recipients.contains("mallory") };\n',
        encoding="utf-8",
    )
    layer = CedarLayer.from_dir(tmp_path, "B")
    assert layer.reads_recipients
    assert not CedarLayer(POLICIES, "B").reads_recipients
    assert key_for(layer) is cache_key_with_recipients
    engine = PolicyEngineImpl(Kernel("B"), layer, PolicyConfig())
    bob = PolicyRequest("mail", "send", ToolSpec(), (), BOTTOM, ("bob",), "user")
    assert engine.decide(bob).allowed
    assert not engine.decide(replace(bob, recipients=("mallory",))).allowed


def test_steady_traffic_with_new_recipients_hits_the_cache() -> None:
    """Every call names a new address; the label tuple repeats, so after warm-up it hits."""
    engine = cached("B", size=64)
    spec = ToolSpec(consequential=True, recipient_args=(RecipientArg(path="$['to']"),))
    for i in range(200):
        request = PolicyRequest(
            "mail", "send", spec, (ArgLabel("$['to']", BOTTOM),), BOTTOM,
            (f"user{i}@example.com",), "user",
        )  # fmt: skip
        assert engine.decide(request).allowed
    assert engine.stats().hits == 199
