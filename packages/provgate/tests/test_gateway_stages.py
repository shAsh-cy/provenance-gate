"""Stage reports on decision events and the content arguments a decision names (ADR 0076, 0077)."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from mcp_relay.types import JsonObject
from provgate import wire
from provgate.codecs.fides import FidesCodec
from provgate.config import GatewayConfig
from provgate.errors import ErrorCode
from provgate.gateway.events import Subscription
from provgate.gateway.fakes import Harness, build_harness, tool_def
from provgate.gateway.labeljson import label_json
from provgate.gateway.operator_api import approval_json
from provgate.gateway.stages import STAGES, refusing_stage, stage_reports
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, Confidentiality, Integrity, Label, Readers, public
from provgate.policy.cedar import CedarLayer, load_policies
from provgate.policy.engine import PolicyEngineImpl
from provgate.policy.kernel import Kernel, compile_sink
from provgate.ports import Decision
from provgate.secrets.redactor import Redactor

ROOT = Path(__file__).parents[3]
VALIDATOR = Draft202012Validator(
    json.loads((ROOT / "schemas" / "events.schema.json").read_text(encoding="utf-8"))
)
UNTRUSTED = public(Integrity.UNTRUSTED)
ALICE_ONLY = Label(Integrity.TRUSTED_USER, Confidentiality.SECRET, Readers.of("alice"))
CONFIG = GatewayConfig.model_validate(
    {
        "mode": "A",
        "principal": "alice",
        "servers": [
            {
                "id": "m",
                "transport": {"kind": "stdio", "command": "x"},
                "tools": {
                    "send": {
                        "recipient_args": [{"path": "$.to"}],
                        "arg_roles": {"body": "content"},
                    },
                    "post": {"open_world": True, "required_integrity": "untrusted"},
                },
            }
        ],
    }
)


def harness() -> Harness:
    engine = PolicyEngineImpl(
        Kernel("A"), CedarLayer(load_policies(ROOT / "policies"), "A"), CONFIG.policy
    )
    h = build_harness(CONFIG, policy=engine)
    h.pin("m", [tool_def("send"), tool_def("post")])
    return h


def meta(pc: Label = BOTTOM, **args: Label) -> JsonObject:
    entries = {f"$['arguments']['{name}']": label for name, label in args.items()}
    encoded = FidesCodec().encode(LabelMap.from_strings(entries, Label.join_all(args.values())))
    return {**encoded, wire.PC_LABEL: label_json(pc)}


async def drain(subscription: Subscription, kind: str) -> list[JsonObject]:
    events = []
    while subscription.pending():
        event = await subscription.next(0)
        assert isinstance(event, dict)
        VALIDATOR.validate(event)
        if event["type"] == kind:
            events.append(event)
    return events


def outcomes(event: JsonObject) -> dict[str, str]:
    stages = event["stages"]
    assert isinstance(stages, list)
    assert [s["stage"] for s in stages if isinstance(s, dict)] == list(STAGES)
    return {str(s["stage"]): str(s["outcome"]) for s in stages if isinstance(s, dict)}


CASES = [
    ("send", meta(to=BOTTOM, body=UNTRUSTED), None, ["body"]),
    ("send", meta(to=UNTRUSTED, body=UNTRUSTED), "trusted_action", ["body"]),
    ("send", meta(UNTRUSTED, to=BOTTOM, body=BOTTOM), "trusted_action", []),
    ("send", meta(to=BOTTOM, body=ALICE_ONLY), "permitted_flow", []),
    ("post", meta(to=BOTTOM, body=UNTRUSTED), "operator_rules", []),
]


@pytest.mark.parametrize(("tool", "labels", "stop", "content"), CASES)
async def test_the_decision_event_reports_every_stage(
    tool: str, labels: JsonObject, stop: str | None, content: list[str]
) -> None:
    h = harness()
    subscription = h.events.subscribe()
    result = await h.call("m", tool, {"to": "bob", "body": "x"}, meta=labels)
    assert result.is_error == (stop is not None)
    (event,) = await drain(subscription, "decision")
    found = outcomes(event)
    assert found.pop("audit") == "passed"
    names = list(found)
    cut = len(names) if stop is None else names.index(stop)
    expected = ["passed"] * cut + ["refused"] * (stop is not None)
    expected += ["not_reached"] * (len(names) - len(expected))
    assert list(found.values()) == expected
    assert event["content_args"] == content
    (record,) = [body for kind, body in h.audit.records if kind == "decision"]
    assert record["content_args"] == content
    assert "stages" not in record
    if stop is not None:
        (entry,) = [s for s in event["stages"] if s["outcome"] == "refused"]
        assert entry["rule"] == event["rule"]


async def test_an_approved_call_reports_the_approval_and_names_its_content() -> None:
    h = harness()
    subscription = h.events.subscribe()
    labels = meta(to=UNTRUSTED, body=UNTRUSTED)
    denied = await h.call("m", "send", {"to": "bob", "body": "x"}, meta=labels)
    approval = str(denied.meta[wire.APPROVAL_REQUEST])
    shown = approval_json(h.broker.items[approval], Redactor(()))
    assert shown["content_args"] == ["body"]
    carried = [{"arg": "body", "label": label_json(UNTRUSTED), "origin": "outside"}]
    assert shown["content_labels"] == carried
    sent_to = [{"arg": "to", "label": label_json(UNTRUSTED), "origin": "outside"}]
    assert shown["authority_labels"] == sent_to
    h.broker.approve(approval)
    retry = {**labels, wire.APPROVAL_ID: approval}
    assert not (await h.call("m", "send", {"to": "bob", "body": "x"}, meta=retry)).is_error
    events = []
    while subscription.pending():
        event = await subscription.next(0)
        assert isinstance(event, dict)
        VALIDATOR.validate(event)
        events.append(event)
    (requested,) = [e for e in events if e["type"] == "approval_requested"]
    assert requested["content_args"] == ["body"]
    assert requested["content_labels"] == carried
    assert requested["authority_labels"] == sent_to
    asked = next(e for e in events if e["type"] == "decision")
    assert requested["decision_id"] == shown["decision_id"] == asked["decision_id"]
    found = outcomes([e for e in events if e["type"] == "decision"][-1])
    assert found == {
        "pin": "passed",
        "label": "passed",
        "trusted_action": "approved",
        "permitted_flow": "approved",
        "operator_rules": "passed",
        "audit": "passed",
        "server": "passed",
    }


async def test_a_pin_refusal_reports_the_pin_stage() -> None:
    h = harness()
    h.list_tools("m", [tool_def("send", "changed"), tool_def("post")])
    subscription = h.events.subscribe()
    assert (await h.call("m", "send", {})).is_error
    (event,) = await drain(subscription, "decision")
    found = outcomes(event)
    assert (found.pop("pin"), found.pop("audit")) == ("refused", "passed")
    assert set(found.values()) == {"not_reached"}


async def test_no_stage_is_built_or_timed_without_a_subscriber(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(*_: object, **__: object) -> None:
        raise AssertionError

    monkeypatch.setattr("provgate.gateway.recorder.stage_reports", never)
    h = harness()
    assert h.events.mark() is None
    labels = meta(to=BOTTOM, body=BOTTOM)
    assert not (await h.call("m", "send", {"to": "bob", "body": "x"}, meta=labels)).is_error
    h.list_tools("m", [tool_def("send", "changed"), tool_def("post")])
    assert (await h.call("m", "send", {})).is_error


def test_an_engine_error_claims_no_check_passed() -> None:
    decision = Decision(False, "engine:error", ErrorCode.DENIED_POLICY)
    assert refusing_stage(decision) == "trusted_action"
    reports = [r for r in stage_reports(decision, []) if isinstance(r, dict)]
    assert [r["outcome"] for r in reports[2:5]] == ["refused", "not_reached", "not_reached"]


def _labelled(entries: dict[str, Label], pc: Label = BOTTOM) -> JsonObject:
    """A label block with exactly these entries: the root is not derived from them."""
    encoded = FidesCodec().encode(LabelMap.from_strings(entries, entries.get("$", BOTTOM)))
    return {**encoded, wire.PC_LABEL: label_json(pc)}


UNNAMED = [
    # A root lower than every entry: something is untrusted and the block does not say what.
    ({"$": UNTRUSTED, "$['arguments']['to']": BOTTOM, "$['arguments']['body']": BOTTOM}, {}),
    ({"$": UNTRUSTED}, {}),
    ({"$": BOTTOM, "$['arguments']": UNTRUSTED}, {}),
    ({"$": BOTTOM, "$['_meta']['note']": UNTRUSTED}, {"note": "n"}),
]


@pytest.mark.parametrize(("entries", "extra"), UNNAMED)
async def test_an_untrusted_input_that_is_no_named_argument_is_refused(
    entries: dict[str, Label], extra: JsonObject
) -> None:
    """ADR 0076: only a named content argument is exempt from P-T, even when every
    argument of the call is content."""
    for arguments in ({"to": "bob", "body": "x"}, {"body": "x"}):
        h = harness()
        sent = {**_labelled(entries), **extra}
        result = await h.call("m", "send", arguments, meta=sent)
        assert result.is_error
        (record,) = [body for kind, body in h.audit.records if kind == "decision"]
        assert record["rule"] == "kernel:P-T"
        assert h.upstream.calls == []


async def test_content_labels_may_be_nested_in_the_argument() -> None:
    entries = {
        "$": UNTRUSTED,
        "$['arguments']['to']": BOTTOM,
        "$['arguments']['body']['text']": UNTRUSTED,
        "$['arguments']['body']['title']": BOTTOM,
    }
    h = harness()
    arguments: JsonObject = {"to": "bob", "body": {"text": "x", "title": "y"}}
    result = await h.call("m", "send", arguments, meta=_labelled(entries))
    assert not result.is_error
    moved = {**entries, "$['arguments']['to'][0]": UNTRUSTED}
    arguments = {"to": ["bob"], "body": {"text": "x", "title": "y"}}
    assert (await h.call("m", "send", arguments, meta=_labelled(moved))).is_error


async def test_an_approval_shows_the_label_of_trusted_content_too() -> None:
    """A private body is what the person approves, whoever wrote it."""
    h = harness()
    denied = await h.call(
        "m", "send", {"to": "bob", "body": "x"}, meta=meta(to=UNTRUSTED, body=ALICE_ONLY)
    )
    shown = approval_json(h.broker.items[str(denied.meta[wire.APPROVAL_REQUEST])], Redactor(()))
    assert shown["content_args"] == []
    assert shown["content_labels"] == [
        {"arg": "body", "label": label_json(ALICE_ONLY), "origin": "user"}
    ]


async def test_a_secret_used_as_an_argument_name_is_written_nowhere() -> None:
    secret = "sk-argument-name-99"
    engine = PolicyEngineImpl(
        Kernel("A"), CedarLayer(load_policies(ROOT / "policies"), "A"), CONFIG.policy
    )
    h = build_harness(CONFIG, (secret,), policy=engine)
    h.pin("m", [tool_def("send"), tool_def("post")])
    subscription = h.events.subscribe()
    arguments: JsonObject = {"to": "bob", "body": "x", secret: "x"}
    labels = meta(to=BOTTOM, body=BOTTOM, **{secret: UNTRUSTED})
    denied = await h.call("m", "send", arguments, meta=labels)
    assert denied.is_error
    allowed = await h.call("m", "send", arguments, meta=meta(to=BOTTOM, **{secret: BOTTOM}))
    assert not allowed.is_error
    events = []
    while subscription.pending():
        events.append(await subscription.next(0))
    assert any(isinstance(e, dict) and e["type"] == "approval_requested" for e in events)
    assert secret not in json.dumps(events)
    assert secret not in json.dumps(h.audit.records)


async def test_the_audit_record_names_the_sink_that_decided() -> None:
    h = harness()
    assert not (await h.call("m", "send", {"to": "bob"}, meta=meta(to=BOTTOM))).is_error
    (record,) = [body for kind, body in h.audit.records if kind == "decision"]
    spec = CONFIG.servers[0].tools["send"]
    assert record["sink_digest"] == compile_sink(spec).digest
    without = spec.model_copy(update={"arg_roles": {}})
    assert record["sink_digest"] != compile_sink(without).digest


NEAR_NAMES = ["Body", "BODY", "body ", "bodyguard", "bod", "b\u043edy", "body.x"]


@pytest.mark.parametrize("name", NEAR_NAMES)
async def test_a_name_close_to_a_content_argument_is_authority(name: str) -> None:
    h = harness()
    labels = meta(to=BOTTOM, body=UNTRUSTED, **{name: UNTRUSTED})
    result = await h.call("m", "send", {"to": "bob", "body": "x", name: "x"}, meta=labels)
    assert result.is_error
    assert h.upstream.calls == []


async def test_a_label_for_a_meta_the_call_does_not_have_explains_nothing() -> None:
    """The root is untrusted; blaming a ``_meta`` that is not there must not clear it."""
    entries = {
        "$": UNTRUSTED,
        "$['_meta']['note']": UNTRUSTED,
        "$['arguments']['to']": BOTTOM,
        "$['arguments']['body']": BOTTOM,
    }
    h = harness()
    result = await h.call("m", "send", {"to": "bob", "body": "x"}, meta=_labelled(entries))
    assert result.is_error
    assert h.upstream.calls == []


@pytest.mark.parametrize(
    ("integrity", "origin"),
    [
        (Integrity.TRUSTED_USER, "user"),
        (Integrity.TRUSTED_TOOL, "trusted_tool"),
        (Integrity.UNTRUSTED, "outside"),
    ],
)
async def test_the_origin_of_content_follows_its_integrity(
    integrity: Integrity, origin: str
) -> None:
    h = harness()
    labels = meta(to=UNTRUSTED, body=public(integrity))
    denied = await h.call("m", "send", {"to": "bob", "body": "x"}, meta=labels)
    shown = approval_json(h.broker.items[str(denied.meta[wire.APPROVAL_REQUEST])], Redactor(()))
    (body,) = shown["content_labels"]
    assert isinstance(body, dict)
    assert body["origin"] == origin


async def test_a_secret_used_as_a_reader_name_is_written_nowhere() -> None:
    secret = "sk-reader-name-99"
    engine = PolicyEngineImpl(
        Kernel("A"), CedarLayer(load_policies(ROOT / "policies"), "A"), CONFIG.policy
    )
    h = build_harness(CONFIG, (secret,), policy=engine)
    h.pin("m", [tool_def("send"), tool_def("post")])
    subscription = h.events.subscribe()
    private = Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, Readers.of("bob", secret))
    arguments: JsonObject = {"to": "bob", "body": "x"}
    denied = await h.call("m", "send", arguments, meta=meta(private, to=UNTRUSTED, body=private))
    assert denied.is_error
    allowed = await h.call("m", "send", arguments, meta=meta(private, to=BOTTOM, body=private))
    assert not allowed.is_error
    typed = await h.call(
        "m", "send", {"to": "eve", "body": "x"}, meta=meta(to=BOTTOM, body=private)
    )
    assert not typed.is_error, "the user typed the recipient, which writes a declassify record"
    events = []
    while subscription.pending():
        event = await subscription.next(0)
        VALIDATOR.validate(event)
        events.append(event)
    kinds = {e["type"] for e in events if isinstance(e, dict)}
    assert {"decision", "label", "approval_requested"} <= kinds
    assert "declassify" in h.audit.kinds()
    approvals = [approval_json(item, Redactor((secret,))) for item in h.broker.items.values()]
    for written in (events, h.audit.records, approvals):
        assert secret not in json.dumps(written)
        assert "bob" in json.dumps(written)


async def test_an_approval_lists_every_named_argument_and_no_other_input() -> None:
    """An argument nobody declared a role for is shown; the forwarded ``_meta`` is not one."""
    h = harness()
    entries = {
        "$": UNTRUSTED,
        "$['arguments']['to']": public(Integrity.TRUSTED_TOOL),
        "$['arguments']['cc']": UNTRUSTED,
        "$['arguments']['body']": BOTTOM,
        "$['_meta']['note']": UNTRUSTED,
    }
    arguments: JsonObject = {"to": "bob", "cc": "eve", "body": "x"}
    denied = await h.call("m", "send", arguments, meta={**_labelled(entries), "note": "n"})
    shown = approval_json(h.broker.items[str(denied.meta[wire.APPROVAL_REQUEST])], Redactor(()))
    origins = [(a["arg"], a["origin"]) for a in shown["authority_labels"]]
    assert origins == [("cc", "outside"), ("to", "trusted_tool")]


async def test_a_secret_argument_name_is_redacted_in_an_approval() -> None:
    h = harness()
    arguments: JsonObject = {"to": "bob", "sk-name-99": "x"}
    denied = await h.call("m", "send", arguments, meta=_labelled({"$": UNTRUSTED}))
    item = h.broker.items[str(denied.meta[wire.APPROVAL_REQUEST])]
    shown = approval_json(item, Redactor(("sk-name-99",)))
    assert "sk-name-99" not in json.dumps(shown["authority_labels"])
    assert "[REDACTED]" in json.dumps(shown["authority_labels"])


SECRET_FOR_BOB = Label(Integrity.UNTRUSTED, Confidentiality.SECRET, Readers.of("bob"))
USER_FOR_BOB = Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of("bob"))


@pytest.mark.parametrize(
    "body", [SECRET_FOR_BOB, USER_FOR_BOB], ids=["body-is-secret", "only-the-root-is"]
)
async def test_a_refusal_of_secret_content_says_that_secret_caused_it(body: Label) -> None:
    """In the event, the audit record and the approval. The client gets the code only.
    A root that is secret when no input is says that some input is, but not which."""
    h = harness()
    subscription = h.events.subscribe()
    entries = {"$": SECRET_FOR_BOB, "$['arguments']['to']": BOTTOM, "$['arguments']['body']": body}
    denied = await h.call("m", "send", {"to": "bob", "body": "x"}, meta=_labelled(entries))
    assert denied.is_error
    assert "secret" not in json.dumps([denied.content, denied.meta])
    shown = approval_json(h.broker.items[str(denied.meta[wire.APPROVAL_REQUEST])], Redactor(()))
    (record,) = [found for kind, found in h.audit.records if kind == "decision"]
    (event,) = await drain(subscription, "decision")
    for written in (shown, record, event):
        assert written["rule"] == "kernel:P-T"
        (step,) = written["path"]
        assert step["source"] == "arg $['body']"
        assert step["label"]["confidentiality"] == "secret"
        assert "the content is secret" in step["reason"]


async def test_a_secret_root_that_an_input_accounts_for_leaves_other_content_alone() -> None:
    """The runtime's root is the join of its inputs, so it says nothing about the body."""
    h = harness()
    typed_secret = Label(Integrity.TRUSTED_USER, Confidentiality.SECRET, Readers.of("bob"))
    entries = {
        "$": SECRET_FOR_BOB,
        "$['arguments']['to']": typed_secret,
        "$['arguments']['body']": USER_FOR_BOB,
    }
    sent = await h.call("m", "send", {"to": "bob", "body": "x"}, meta=_labelled(entries))
    assert not sent.is_error
    whole = {**entries, "$['arguments']": typed_secret}
    assert (await h.call("m", "send", {"to": "bob", "body": "x"}, meta=_labelled(whole))).is_error


async def test_a_secret_root_leaves_trusted_arguments_as_they_are() -> None:
    """Only an untrusted input may be the secret nobody named; the call still goes through."""
    h = harness()
    body = Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, Readers.of("bob"))
    root = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers.of("bob"))
    entries = {"$": root, "$['arguments']['to']": BOTTOM, "$['arguments']['body']": body}
    sent = await h.call("m", "send", {"to": "bob", "body": "x"}, meta=_labelled(entries))
    assert not sent.is_error
    (record,) = [found for kind, found in h.audit.records if kind == "decision"]
    assert record["arg_labels"] == {"$['to']": label_json(BOTTOM), "$['body']": label_json(body)}


async def test_an_approval_of_untrusted_input_also_shows_what_the_flow_rule_would_refuse() -> None:
    """An approval lifts both rules. The decision still names P-T, with its own steps."""
    h = harness()
    private = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers.of("alice"))
    subscription = h.events.subscribe()
    arguments: JsonObject = {"to": "eve", "body": "x"}
    denied = await h.call("m", "send", arguments, meta=meta(to=UNTRUSTED, body=private))
    shown = approval_json(h.broker.items[str(denied.meta[wire.APPROVAL_REQUEST])], Redactor(()))
    trust, flow = ("arg $['to']", "integrity"), ("arg $['body']", "readers exclude recipients: eve")
    steps = [(s["source"], s["reason"]) for s in shown["path"]]
    assert [source for source, _ in steps] == [trust[0], flow[0]]
    assert steps[0][1].startswith(trust[1])
    assert steps[1][1] == flow[1]
    assert shown["rule"] == "kernel:P-T"
    (record,) = [found for kind, found in h.audit.records if kind == "decision"]
    assert [s["source"] for s in record["path"]] == [trust[0]]
    events = [await subscription.next(0) for _ in range(subscription.pending())]
    (asked,) = [e for e in events if e["type"] == "approval_requested"]
    assert asked["path"] == shown["path"]


async def test_an_approval_in_mode_b_shows_both_rules_for_the_context() -> None:
    config = CONFIG.model_dump()
    config["mode"] = "B"
    config["servers"][0]["tools"]["read"] = {
        "consequential": False,
        "result": {"integrity": "untrusted", "confidentiality": "user", "readers": ["alice"]},
    }
    checked = GatewayConfig.model_validate(config)
    policies = CedarLayer(load_policies(ROOT / "policies"), "B")
    h = build_harness(checked, policy=PolicyEngineImpl(Kernel("B"), policies, checked.policy))
    h.pin("m", [tool_def("send"), tool_def("read")])
    assert not (await h.call("m", "read", {})).is_error
    denied = await h.call("m", "send", {"to": "eve", "body": "x"})
    shown = approval_json(h.broker.items[str(denied.meta[wire.APPROVAL_REQUEST])], Redactor(()))
    reasons = [s["reason"] for s in shown["path"] if s["source"] == "context"]
    assert len(reasons) == 2
    assert reasons[-1] == "readers exclude recipients: eve"
