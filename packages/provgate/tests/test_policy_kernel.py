"""Policy kernel, Cedar layer and engine: examples and error paths."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from provgate.codecs.fides import LABELS_KEY, FidesCodec
from provgate.config import GatewayConfig, PolicyConfig, RecipientArg, ServerConfig, ToolSpec
from provgate.errors import ErrorCode
from provgate.labelmap import LabelMap
from provgate.labels import (
    ANY,
    BOTTOM,
    UNTRUSTED_PUBLIC,
    Confidentiality,
    Integrity,
    Label,
    Readers,
    private_to,
    public,
)
from provgate.policy.cedar import (
    CONTEXT_ATTRIBUTES,
    CedarLayer,
    CedarLoadError,
    _context,
    check_policy_dir,
    load_policies,
)
from provgate.policy.engine import PolicyEngineImpl, cache_key
from provgate.policy.kernel import (
    UNPARSED_RECIPIENT,
    Kernel,
    SinkTable,
    check_permitted_flow,
    compile_sink,
    extract_recipients,
)
from provgate.ports import ArgLabel, Decision, PolicyRequest
from provgate.testing import PRINCIPALS, labels

ROOT = Path(__file__).resolve().parents[3]
POLICIES = load_policies(ROOT / "policies")
SEND = ToolSpec(recipient_args=(RecipientArg(path="$.to"),))
FETCH = ToolSpec(open_world=True, recipient_args=(RecipientArg(path="$.url", extract="url_host"),))
POST = ToolSpec(open_world=True)
URL_SINK = compile_sink(ToolSpec(recipient_args=(RecipientArg(path="$.u", extract="url_host"),)))
EMAIL_SINK = compile_sink(
    ToolSpec(recipient_args=(RecipientArg(path="$.e", extract="email_domain"),))
)


def req(
    spec: ToolSpec,
    args: dict[str, Label],
    control: Label = BOTTOM,
    recipients: tuple[str, ...] = (),
    tool: str = "send",
) -> PolicyRequest:
    arg_labels = tuple(ArgLabel(f"$['{k}']", v) for k, v in args.items())
    return PolicyRequest("mail", tool, spec, arg_labels, control, recipients, "user")


def engine(mode: str = "B", cache_size: int = 16) -> PolicyEngineImpl:
    return PolicyEngineImpl(
        Kernel(mode),  # type: ignore[arg-type]
        CedarLayer(POLICIES, mode),  # type: ignore[arg-type]
        PolicyConfig(cache_size=cache_size),
    )


# ---- recipients -----------------------------------------------------------------


def test_extract_recipients_by_kind() -> None:
    spec = ToolSpec(
        recipient_args=(
            RecipientArg(path="$.to"),
            RecipientArg(path="$.url", extract="url_host"),
            RecipientArg(path="$.cc", extract="email_domain"),
            RecipientArg(path="$.list[1]"),
        )
    )
    sink = compile_sink(spec)
    args = {
        "to": ["bob", "alice", "bob"],
        "url": "https://Bank.Example:443/x?y=1",
        "cc": "Ann@Mail.Example",
        "list": ["a", "z"],
    }
    assert extract_recipients(sink, args) == ("alice", "bank.example", "bob", "mail.example", "z")


@pytest.mark.parametrize(
    ("extract", "value"),
    [
        ("url_host", "no host"),
        ("url_host", "http://[::1"),
        ("email_domain", "nobody@"),
        ("value", 7),
    ],
)
def test_unreadable_recipient_is_unparsed(extract: str, value: object) -> None:
    sink = compile_sink(ToolSpec(recipient_args=(RecipientArg(path="$.x", extract=extract),)))  # type: ignore[arg-type]
    assert extract_recipients(sink, {"x": value}) == (UNPARSED_RECIPIENT,)  # type: ignore[dict-item]


@pytest.mark.parametrize(
    "value",
    [
        "https://evil.example\\@good.example/",
        "https://evil.example\\good.example/",
        "https://user@good.example/",
        "https://good.example:pw@evil.example/",
        "https://good.example /x",
        " https://good.example/",
        "https://good.example/\n",
        "https://go\tod.example/",
        "https://good.example\x00.evil.example/",
        "https://evil.example\uff0fgood.example/",
        "https://good.example:99999/",
        "https:evil.example",
        "https:///evil.example",
    ],
)
def test_url_parser_differentials_are_unparsed(value: str) -> None:
    assert extract_recipients(URL_SINK, {"u": value}) == (UNPARSED_RECIPIENT,)


@pytest.mark.parametrize(
    "value",
    [
        "eve@evil.example,bob@good.example",
        "eve@evil.example;bob@good.example",
        "Eve <eve@evil.example>",
        '"eve@evil.example"@good.example',
        "eve@evil.example\n@good.example",
        "bob@good.example\n",
        " bob@good.example",
        "bob@good.example (eve@evil.example)",
        "eve%evil.example@good.example",
        "evil.example!eve@good.example",
        "@good.example",
        "bob@good..example",
        "bob@[127.0.0.1]",
        "bob@g\u043eod.example",
    ],
)
def test_email_that_is_not_one_plain_address_is_unparsed(value: str) -> None:
    assert extract_recipients(EMAIL_SINK, {"e": value}) == (UNPARSED_RECIPIENT,)


@pytest.mark.parametrize(
    ("extract", "value", "expected"),
    [
        ("url_host", "http://[::1]:8080/a", "::1"),
        ("url_host", "https://good.example", "good.example"),
        ("email_domain", "o'brien+tag@a-b.Example", "a-b.example"),
    ],
)
def test_plain_recipients_are_read(extract: str, value: str, expected: str) -> None:
    sink = compile_sink(ToolSpec(recipient_args=(RecipientArg(path="$.x", extract=extract),)))  # type: ignore[arg-type]
    assert extract_recipients(sink, {"x": value}) == (expected,)


_URL_CHARS = st.sampled_from([*"ab.:/\\@?#[]% \t\n,;<>\"'", "https://", "good.example"])
_EMAIL_CHARS = st.sampled_from([*"ab.@,;<>\"' \n()%!", "good.example", "\u043e"])


@given(st.lists(_URL_CHARS, max_size=8).map("".join))
def test_extracted_host_is_where_every_parser_puts_it(value: str) -> None:
    """A read host is the whole authority (or its host before a port): nothing hides before it."""
    (host,) = extract_recipients(URL_SINK, {"u": value})
    if host == UNPARSED_RECIPIENT:
        return
    assert value.isascii()
    assert value.isprintable()
    assert not any(c in value for c in " \\")
    authority = value.split("//", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    assert "@" not in authority
    bare = authority[1 : authority.index("]")] if authority.startswith("[") else authority
    assert bare.lower().partition(":")[0] == host or bare.lower() == host


@given(st.lists(_EMAIL_CHARS, max_size=8).map("".join))
def test_extracted_domain_is_the_only_domain(value: str) -> None:
    (domain,) = extract_recipients(EMAIL_SINK, {"e": value})
    if domain == UNPARSED_RECIPIENT:
        return
    local, at, rest = value.partition("@")
    assert at
    assert local
    assert rest.lower() == domain
    assert not any(c in value for c in ',;<>"() \n%!')


def test_missing_recipient_argument_is_unparsed() -> None:
    """A sink that names recipients cannot be called with none to skip P-F."""
    sink = compile_sink(ToolSpec(recipient_args=(RecipientArg(path="$.to[3]"),)))
    assert extract_recipients(sink, {"to": ["a"]}) == (UNPARSED_RECIPIENT,)
    assert extract_recipients(sink, {}) == (UNPARSED_RECIPIENT,)
    assert extract_recipients(compile_sink(ToolSpec()), {}) == ()


def test_omitted_recipient_argument_cannot_carry_private_data() -> None:
    recipients = Kernel("B").recipients(SEND, {"body": "x"})
    secret = private_to(Integrity.TRUSTED_USER, "alice")
    decision = engine().decide(req(SEND, {"body": secret}, recipients=recipients))
    assert (decision.allowed, decision.rule) == (False, "kernel:P-F")


@pytest.mark.parametrize(
    ("path", "arguments"),
    [
        ("$.cc[0]", {"cc": "eve@evil.example"}),
        ("$.cc[0]", {"cc": {"0": "eve@evil.example"}}),
        ("$.msg.to", {"msg": "eve"}),
        ("$.msg.to", {"msg": ["eve"]}),
    ],
)
def test_wrong_shape_cannot_hide_a_recipient(path: str, arguments: dict[str, object]) -> None:
    sink = compile_sink(ToolSpec(recipient_args=(RecipientArg(path=path),)))
    assert extract_recipients(sink, arguments) == (UNPARSED_RECIPIENT,)  # type: ignore[arg-type]


def test_sink_table_is_bounded_and_reuses() -> None:
    table = SinkTable(capacity=2)
    table.preload([SEND, FETCH])
    assert table.get(SEND) is table.get(ToolSpec(recipient_args=(RecipientArg(path="$.to"),)))
    table.get(POST)
    assert len(table) == 2
    assert compile_sink(SEND).digest != compile_sink(FETCH).digest


# ---- P-T and P-F ----------------------------------------------------------------------


def test_untrusted_argument_denies_trusted_action_with_path() -> None:
    decision = engine().decide(
        req(SEND, {"to": BOTTOM, "body": UNTRUSTED_PUBLIC}, recipients=("bob",))
    )
    assert decision == Decision(
        False,
        "kernel:P-T",
        ErrorCode.DENIED_TRUSTED_ACTION,
        decision.path,
    )
    assert [s.source for s in decision.path] == ["arg $['body']"]
    assert "below trusted_tool" in decision.path[0].reason


def test_control_label_named_pc_in_mode_a_and_context_in_mode_b() -> None:
    request = req(SEND, {"to": BOTTOM}, control=UNTRUSTED_PUBLIC, recipients=("bob",))
    assert [s.source for s in engine("A").decide(request).path] == ["pc"]
    assert [s.source for s in engine("B").decide(request).path] == ["context"]


def test_private_data_to_other_recipient_denies_flow() -> None:
    secret = private_to(Integrity.TRUSTED_USER, "alice")
    decision = engine().decide(req(SEND, {"to": BOTTOM, "body": secret}, recipients=("mallory",)))
    assert (decision.allowed, decision.rule, decision.code) == (
        False,
        "kernel:P-F",
        ErrorCode.DENIED_FLOW,
    )
    assert decision.path[0].reason == "readers exclude recipients: mallory"


def test_control_label_readers_take_part_in_flow() -> None:
    private_pc = private_to(Integrity.TRUSTED_USER, "alice")
    decision = engine().decide(req(SEND, {"to": BOTTOM}, private_pc, recipients=("mallory",)))
    assert decision.rule == "kernel:P-F"
    assert [s.source for s in decision.path] == ["context"]


@pytest.mark.parametrize("level", [Confidentiality.USER, Confidentiality.SECRET])
def test_non_public_data_without_named_readers_reaches_no_recipient(
    level: Confidentiality,
) -> None:
    """Readers ANY on user or secret data name nobody, as the fides encoding says."""
    unnamed = Label(Integrity.TRUSTED_USER, level, ANY)
    for spec in (SEND, FETCH):
        decision = engine().decide(req(spec, {"body": unnamed}, recipients=("bob",)))
        assert (decision.allowed, decision.rule) == (False, "kernel:P-F")
        assert decision.path[0].reason == "readers exclude recipients: bob"
    pc_only = engine().decide(req(SEND, {"to": BOTTOM}, unnamed, recipients=("bob",)))
    assert [s.source for s in pc_only.path] == ["context"]
    assert engine().decide(req(SEND, {"body": BOTTOM}, recipients=("bob",))).allowed


@given(labels, st.sampled_from(PRINCIPALS))
def test_flow_to_a_recipient_is_no_laxer_than_the_fides_encoding(
    label: Label, recipient: str
) -> None:
    """P-F lets a label reach a recipient only if its wire reader list does."""
    sink = compile_sink(SEND)
    request = req(SEND, {"body": label}, recipients=(recipient,))
    wire = FidesCodec().encode(LabelMap.whole(label))[LABELS_KEY]["$"]["confidentiality"]  # type: ignore[index, call-overload]
    on_wire = "public" in wire or recipient in wire  # type: ignore[operator]
    assert check_permitted_flow(sink, request, "context").allowed == on_wire


def test_open_world_without_recipient_needs_public_data() -> None:
    user_any = Label(Integrity.TRUSTED_USER, Confidentiality.USER, ANY)
    denied = engine().decide(req(POST, {"body": user_any}))
    assert denied.rule == "kernel:P-F"
    assert denied.path[0].reason == "open-world sink needs public data"
    allowed = engine().decide(req(POST, {"body": BOTTOM}))
    assert allowed == Decision(True, "cedar:permit-after-kernel")


def test_private_data_cannot_reach_a_tool_the_operator_did_not_list() -> None:
    server = ServerConfig.model_validate({"id": "s", "transport": {"kind": "http", "url": "x"}})
    unlisted = server.spec_for("upload")
    private = private_to(Integrity.TRUSTED_USER, "alice")
    decision = engine().decide(req(unlisted, {"body": private}, tool="upload"))
    assert (decision.allowed, decision.rule) == (False, "kernel:P-F")
    assert decision.path[0].reason == "open-world sink needs public data"


def test_open_world_with_untrusted_context_needs_approval() -> None:
    request = req(POST, {"body": BOTTOM}, control=public(Integrity.UNTRUSTED), tool="post")
    request = PolicyRequest(
        "web", "post", ToolSpec(open_world=True, required_integrity="untrusted"),
        request.arg_labels, request.control_label, (), "user",
    )  # fmt: skip
    decision = engine().decide(request)
    assert (decision.allowed, decision.code, decision.rule) == (
        False,
        ErrorCode.APPROVAL_REQUIRED,
        "cedar:approval-open-world-consequential",
    )
    approved = engine().decide_approved(request)
    assert approved == Decision(True, "cedar:permit-after-kernel")


def test_non_consequential_skips_trusted_action() -> None:
    spec = ToolSpec(consequential=False)
    decision = engine().decide(req(spec, {"q": UNTRUSTED_PUBLIC}, UNTRUSTED_PUBLIC))
    assert decision.allowed


# ---- cache ------------------------------------------------------------------------------


def test_varying_only_recipients_changes_a_cached_decision() -> None:
    e = engine()
    body = {"to": BOTTOM, "body": private_to(Integrity.TRUSTED_USER, "alice")}
    assert e.decide(req(SEND, body, recipients=("alice",))).allowed
    assert not e.decide(req(SEND, body, recipients=("mallory",))).allowed


def test_varying_only_readers_changes_a_cached_decision() -> None:
    e = engine()
    alice = Label(Integrity.TRUSTED_USER, Confidentiality.USER, Readers.of("alice"))
    bob = Label(Integrity.TRUSTED_USER, Confidentiality.USER, Readers.of("bob"))
    assert e.decide(req(SEND, {"body": alice}, recipients=("alice",))).allowed
    assert not e.decide(req(SEND, {"body": bob}, recipients=("alice",))).allowed
    pc_alice = engine()
    assert pc_alice.decide(req(SEND, {}, alice, recipients=("alice",))).allowed
    assert not pc_alice.decide(req(SEND, {}, bob, recipients=("alice",))).allowed


def test_cache_hits_lru_and_clear() -> None:
    e = engine(cache_size=1)
    a = req(SEND, {"to": BOTTOM}, recipients=("bob",))
    b = req(SEND, {"to": BOTTOM}, recipients=())
    e.decide(a)
    e.decide(a)
    e.decide(b)
    e.decide(a)
    stats = e.stats()
    assert (stats.hits, stats.misses, stats.size, stats.capacity) == (1, 3, 1, 1)
    e.clear()
    assert e.stats().size == 0
    assert cache_key(a) != cache_key(b)


def test_argument_order_does_not_change_the_key() -> None:
    one = req(SEND, {"a": BOTTOM, "b": UNTRUSTED_PUBLIC})
    two = PolicyRequest(
        one.server_id, one.tool, one.spec, tuple(reversed(one.arg_labels)),
        one.control_label, one.recipients, one.principal,
    )  # fmt: skip
    assert cache_key(one) == cache_key(two)


# ---- failures deny ------------------------------------------------------------------------


class _Exploding:
    def decide(self, request: PolicyRequest) -> Decision:
        raise RuntimeError("boom")

    def decide_approved(self, request: PolicyRequest) -> Decision:
        raise RuntimeError("boom")


def test_any_exception_denies_and_is_not_cached() -> None:
    e = PolicyEngineImpl(Kernel("B"), _Exploding(), PolicyConfig())
    request = req(SEND, {"to": BOTTOM}, recipients=("bob",))
    decision = e.decide(request)
    assert (decision.allowed, decision.rule, decision.code) == (
        False,
        "engine:error",
        ErrorCode.DENIED_POLICY,
    )
    assert e.stats().size == 0
    assert not e.decide_approved(request).allowed


def test_bad_request_denies() -> None:
    bad = PolicyRequest("mail", "send", SEND, ([],), BOTTOM, (), "user")  # type: ignore[arg-type]
    assert not engine().decide(bad).allowed
    broken = PolicyRequest("mail", "send", None, (), BOTTOM, (), "user")  # type: ignore[arg-type]
    assert not engine(cache_size=0).evaluate(broken).allowed


def test_from_config_preloads_sinks(tmp_path: Path) -> None:
    server = ServerConfig.model_validate(
        {
            "id": "mail",
            "transport": {"kind": "http", "url": "http://x"},
            "tools": {"send": SEND.model_dump()},
        }
    )
    config = GatewayConfig(servers=(server,))
    e = PolicyEngineImpl.from_config(config, ROOT)
    assert len(e.kernel.sinks) == 2
    assert e.decide(req(SEND, {"to": BOTTOM}, recipients=("bob",))).allowed


# ---- Cedar loading ---------------------------------------------------------------------------


def _policy_dir(tmp_path: Path, text: str) -> Path:
    shutil.copy(ROOT / "policies" / "schema.cedarschema", tmp_path)
    (tmp_path / "ops.cedar").write_text(text)
    return tmp_path


PERMIT = '@id("p")\npermit (principal, action == Action::"call", resource);\n'


def test_hard_forbid_beats_approval_forbid(tmp_path: Path) -> None:
    text = PERMIT + (
        '@id("no-bank")\nforbid (principal, action, resource) when { resource.name == "send" };\n'
        '@id("ask")\n@approval("required")\nforbid (principal, action, resource);\n'
    )
    layer = CedarLayer.from_dir(_policy_dir(tmp_path, text), "B")
    assert layer.policy_ids == ("ask", "no-bank", "p")
    decision = layer.decide(req(SEND, {}))
    assert (decision.rule, decision.code) == ("cedar:no-bank", ErrorCode.DENIED_POLICY)
    assert layer.decide_approved(req(SEND, {})).code == ErrorCode.DENIED_POLICY


def test_no_permit_is_default_deny(tmp_path: Path) -> None:
    text = '@id("never")\npermit (principal, action, resource) when { context.mode == "Z" };\n'
    layer = CedarLayer.from_dir(_policy_dir(tmp_path, text), "B")
    assert layer.decide(req(SEND, {})) == Decision(
        False, "cedar:default-deny", ErrorCode.DENIED_POLICY
    )


def test_evaluation_error_denies(tmp_path: Path) -> None:
    text = PERMIT + (
        '@id("overflow")\nforbid (principal, action, resource)'
        " when { context.integrity * 9223372036854775807 * 2 > 0 };\n"
    )
    layer = CedarLayer.from_dir(_policy_dir(tmp_path, text), "B")
    decision = layer.decide(req(SEND, {}, control=BOTTOM))
    assert (decision.allowed, decision.rule) == (False, "cedar:error")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("permit (principal, action, resource);\n", "@id"),
        (PERMIT + PERMIT, "duplicate"),
        ('@id("x")\npermit (principal, action, resource) when { context.nope };\n', "ops.cedar"),
        ('@id("t")\npermit (principal == ?principal, action, resource);\n', "templates"),
        ("", "no \\*.cedar"),
    ],
)
def test_bad_policies_fail_to_load(tmp_path: Path, text: str, message: str) -> None:
    directory = _policy_dir(tmp_path, text)
    if not text:
        (directory / "ops.cedar").unlink()
    with pytest.raises(CedarLoadError, match=message):
        load_policies(directory)


def test_same_id_in_two_files_fails(tmp_path: Path) -> None:
    directory = _policy_dir(tmp_path, PERMIT)
    (directory / "more.cedar").write_text(PERMIT)
    with pytest.raises(CedarLoadError, match="defined twice"):
        load_policies(directory)


def test_missing_schema_fails(tmp_path: Path) -> None:
    with pytest.raises(CedarLoadError, match="schema"):
        load_policies(tmp_path)


# ---- argument roles (ADR 0076) -----------------------------------------------------

MAIL = ToolSpec(
    open_world=True,
    recipient_args=(RecipientArg(path="$.to"),),
    arg_roles={"subject": "content", "body": "content"},
)


def test_untrusted_content_does_not_exempt_the_recipient() -> None:
    """Two content arguments, both untrusted: the recipient is still checked."""
    args = {"to": UNTRUSTED_PUBLIC, "subject": UNTRUSTED_PUBLIC, "body": UNTRUSTED_PUBLIC}
    decision = engine("A").decide(req(MAIL, args, recipients=("bob",)))
    assert (decision.allowed, decision.rule) == (False, "kernel:P-T")
    assert [s.source for s in decision.path] == ["arg $['to']"]


def test_the_default_policy_lets_untrusted_content_reach_a_typed_recipient() -> None:
    """The open-world rule reads the authority arguments only, in mode A only."""
    args = {"to": BOTTOM, "body": UNTRUSTED_PUBLIC}
    request = req(MAIL, args, recipients=("bob",))
    assert engine("A").decide(request).allowed
    asked = CedarLayer(POLICIES, "B").decide(request)
    assert asked.rule == "cedar:approval-open-world-consequential"


def test_a_cached_decision_is_not_reused_for_other_roles() -> None:
    args = {"to": BOTTOM, "body": UNTRUSTED_PUBLIC}
    cached = engine("A")
    assert cached.decide(req(MAIL, args, recipients=("bob",))).allowed
    bare = MAIL.model_copy(update={"arg_roles": {}})
    assert not cached.decide(req(bare, args, recipients=("bob",))).allowed


# ---- an old policy directory --------------------------------------------------------


def _old_directory(tmp_path: Path, attribute: str) -> Path:
    for name in ("schema.cedarschema", "default.cedar"):
        shutil.copy(ROOT / "policies" / name, tmp_path / name)
    schema = tmp_path / "schema.cedarschema"
    lines = schema.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if not line.strip().startswith(f"{attribute}:")]
    assert len(kept) == len(lines) - 1
    schema.write_text("".join(kept), encoding="utf-8")
    rules = tmp_path / "default.cedar"
    text = rules.read_text(encoding="utf-8")
    rules.write_text(text.replace("context.authority_integrity", "context.integrity"), "utf-8")
    return tmp_path


def test_a_schema_without_a_context_attribute_is_refused_at_load(tmp_path: Path) -> None:
    """It used to load, and then every call was refused with cedar:error."""
    old = _old_directory(tmp_path, "authority_integrity")
    problem = check_policy_dir(old)
    assert problem is not None
    assert "context.authority_integrity" in problem
    assert str(old / "schema.cedarschema") in problem
    assert "\n" not in problem
    with pytest.raises(CedarLoadError, match="authority_integrity"):
        load_policies(old)
    assert check_policy_dir(ROOT / "policies") is None


def test_the_load_check_knows_every_attribute_a_request_sends() -> None:
    assert set(_context(req(SEND, {}), "A", False)) == set(CONTEXT_ATTRIBUTES)


@pytest.mark.parametrize("integrity", [Integrity.UNTRUSTED, Integrity.TRUSTED_TOOL])
def test_a_secret_content_argument_is_read_by_the_trust_rule(integrity: Integrity) -> None:
    """In mode A; its reader is the recipient, so P-F has nothing to refuse."""
    body = Label(integrity, Confidentiality.SECRET, Readers.of("bob"))
    decision = engine("A").decide(req(MAIL, {"to": BOTTOM, "body": body}, recipients=("bob",)))
    assert decision.allowed == (integrity != Integrity.UNTRUSTED)
    if not decision.allowed:
        assert decision.rule == "kernel:P-T"
        assert [s.source for s in decision.path] == ["arg $['body']"]
        assert "the content is secret" in decision.path[0].reason


def test_only_a_refusal_caused_by_secret_content_says_so() -> None:
    secret = Label(Integrity.UNTRUSTED, Confidentiality.SECRET, Readers.of("bob"))
    refused = engine("A").decide(req(MAIL, {"to": secret, "body": BOTTOM}, recipients=("bob",)))
    assert [s.reason for s in refused.path] == ["integrity untrusted is below trusted_tool"]
    labels = {"to": secret, "body": secret}
    in_b = engine("B").decide(req(MAIL, labels, control=secret, recipients=("bob",)))
    assert in_b.rule == "kernel:P-T"
    assert not any("the content is secret" in s.reason for s in in_b.path)
