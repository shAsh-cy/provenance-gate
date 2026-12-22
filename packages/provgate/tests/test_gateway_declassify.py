"""The gateway's side of ADR 0063: endorsed recipients and ``declassify`` records.

A mode A call whose recipient the user typed carries it in the policy request;
a call P-F allowed only because of it writes one ``declassify`` audit record
per recipient. Mode B, and mode A with ``policy.declassify_user_recipients``
off, endorse nothing.
"""

import asyncio
from typing import Any

from hypothesis import given
from hypothesis import strategies as st
from mcp_relay.types import JsonObject, ToolCall
from provgate import wire
from provgate.codecs.fides import FidesCodec
from provgate.config import GatewayConfig
from provgate.gateway.fakes import Harness, KernelPolicy, build_harness, hash_call, tool_def
from provgate.gateway.labeljson import label_json
from provgate.gateway.modes import mcp_reserved
from provgate.gateway.policy_stage import upstream_meta
from provgate.jsonpath import Path, format_path, parse
from provgate.labelmap import LabelMap
from provgate.labels import (
    ANY,
    BOTTOM,
    Confidentiality,
    Integrity,
    Label,
    Readers,
    private_to,
)
from provgate.policy.kernel import Kernel
from provgate.ports import Decision, PolicyRequest

SECRET = "bob-secret-alias"
CONFIG: dict[str, Any] = {
    "principal": "alice",
    "servers": [
        {
            "id": "mail",
            "transport": {"kind": "stdio", "command": "mail-server"},
            "tools": {
                "send_email": {
                    "trusted": True,
                    "required_integrity": "trusted_tool",
                    "recipient_args": [{"path": "$.to"}],
                },
            },
        }
    ],
}
USER_DATA = private_to(Integrity.TRUSTED_TOOL, "alice")
TOOL_TEXT = Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC)


class RealKernel(KernelPolicy):
    """The kernel's own P-T and P-F, so endorsement takes effect."""

    def decide(self, request: PolicyRequest) -> Decision:
        self.requests.append(request)
        return Kernel("A").check(request)


def harness(mode: str = "A", secrets: tuple[str, ...] = (), **policy: Any) -> Harness:
    config = GatewayConfig.model_validate({**CONFIG, "mode": mode, "policy": policy})
    h = build_harness(config, secrets, policy=RealKernel())
    h.pin("mail", [tool_def("send_email")])
    return h


def meta(to: Label, body: Label, pc: Label = BOTTOM) -> JsonObject:
    labels = {"$['arguments']['to']": to, "$['arguments']['body']": body}
    encoded = FidesCodec().encode(LabelMap.from_strings(labels, to.join(body)))
    return {**encoded, wire.PC_LABEL: label_json(pc)}


def declassify_records(h: Harness) -> list[JsonObject]:
    return [body for kind, body in h.audit.records if kind == "declassify"]


async def send(h: Harness, to: object, labels: JsonObject) -> bool:
    result = await h.call("mail", "send_email", {"to": to, "body": "report"}, meta=labels)
    return not result.is_error


async def test_a_typed_recipient_is_endorsed_and_audited() -> None:
    h = harness()
    assert await send(h, "bob", meta(BOTTOM, USER_DATA))
    request = h.policy.requests[-1]
    assert request.endorsed_recipients == ("bob",)
    (record,) = declassify_records(h)
    decision = next(body for kind, body in h.audit.records if kind == "decision")
    assert record["decision_id"] == decision["decision_id"]
    assert record["recipient"] == "bob"
    assert record["tool"] == "send_email"
    # P-F reads each argument's own label: the typed recipient is public and needs
    # no declassification; only the user data does (ADR 0063, Amended).
    assert [v["source"] for v in record["values"]] == ["arg $['body']"]
    assert record["values"][0]["label"] == label_json(USER_DATA)
    assert record["call_hash"] == decision["call_hash"]


async def test_the_recipient_in_the_record_is_redacted() -> None:
    h = harness(secrets=(SECRET,))
    assert await send(h, SECRET, meta(BOTTOM, USER_DATA))
    (record,) = declassify_records(h)
    assert SECRET not in str(record)


async def test_the_request_root_does_not_hide_a_typed_recipient() -> None:
    """The root of the label block is the join of every argument; endorsement reads
    the recipient's own entry."""
    h = harness()
    assert await send(h, "bob", meta(BOTTOM, USER_DATA))
    request = h.policy.requests[-1]
    by_path = {a.path: a.label for a in request.arg_labels}
    # The root's integrity is that of ``body``, which has its own entry, so it says
    # nothing about ``to`` (ADR 0076).
    assert by_path["$['to']"].integrity == Integrity.TRUSTED_USER
    assert by_path["$['body']"].integrity == Integrity.TRUSTED_TOOL
    assert request.endorsed_recipients == ("bob",)


async def test_a_recipient_from_tool_data_is_denied_and_not_audited() -> None:
    h = harness()
    assert not await send(h, "bob", meta(TOOL_TEXT, USER_DATA))
    assert h.policy.requests[-1].endorsed_recipients == ()
    assert declassify_records(h) == []


async def test_a_lower_pc_endorses_nothing() -> None:
    h = harness()
    assert not await send(h, "bob", meta(BOTTOM, USER_DATA, pc=TOOL_TEXT))
    assert h.policy.requests[-1].endorsed_recipients == ()


async def test_readers_that_already_name_the_recipient_write_no_record() -> None:
    h = harness()
    shared = Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, Readers.of("bob"))
    assert await send(h, "bob", meta(BOTTOM, shared))
    assert declassify_records(h) == []


async def test_the_switch_turns_declassification_off() -> None:
    h = harness(declassify_user_recipients=False)
    assert not await send(h, "bob", meta(BOTTOM, USER_DATA))
    assert h.policy.requests[-1].endorsed_recipients == ()
    assert declassify_records(h) == []


async def test_mode_b_endorses_nothing() -> None:
    h = harness(mode="B")
    await send(h, "bob", {})
    assert h.policy.requests[-1].endorsed_recipients == ()
    assert declassify_records(h) == []


async def test_an_approved_call_writes_no_declassify_record() -> None:
    h = harness()
    labels = meta(TOOL_TEXT, USER_DATA)
    denied = await h.call("mail", "send_email", {"to": "bob", "body": "x"}, meta=labels)
    approval = denied.meta[wire.APPROVAL_REQUEST]
    assert isinstance(approval, str)
    h.broker.approve(approval)
    retry = {**labels, wire.APPROVAL_ID: approval}
    result = await h.call("mail", "send_email", {"to": "bob", "body": "x"}, meta=retry)
    assert not result.is_error
    assert declassify_records(h) == []


async def test_secret_data_the_recipient_may_read_does_not_block_endorsed_user_data() -> None:
    """P-F judges each argument on its own label, as the runtime's pre-check does.

    The request root is the join of every argument and so secret; joined into the
    user data it would make that data undeclassifiable and deny the call.
    """
    h = harness()
    shared = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers.of("bob"))
    labels = {
        "$['arguments']['to']": BOTTOM,
        "$['arguments']['body']": USER_DATA,
        "$['arguments']['att']": shared,
    }
    encoded = FidesCodec().encode(LabelMap.from_strings(labels, Label.join_all(labels.values())))
    sent: JsonObject = {**encoded, wire.PC_LABEL: label_json(BOTTOM)}
    arguments = {"to": "bob", "body": "report", "att": "key"}
    result = await h.call("mail", "send_email", arguments, meta=sent)
    assert not result.is_error
    by_path = {a.path: a.label for a in h.policy.requests[-1].arg_labels}
    # P-T reads each argument's own integrity too: the root only repeats the lowest.
    assert {path: label.integrity for path, label in by_path.items()} == {
        "$['to']": Integrity.TRUSTED_USER,
        "$['body']": Integrity.TRUSTED_TOOL,
        "$['att']": Integrity.TRUSTED_TOOL,
    }
    assert by_path["$['att']"].confidentiality == Confidentiality.SECRET
    assert by_path["$['body']"].confidentiality == Confidentiality.USER
    (record,) = declassify_records(h)
    assert [v["source"] for v in record["values"]] == ["arg $['body']"]


async def test_the_decision_record_and_call_hash_carry_the_labels_decided_on() -> None:
    """An auditor replaying P-F on the record gets the recorded verdict, and an
    approval binds the labels the decision used; a retry still matches it."""
    h = harness()
    shared = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers.of("bob"))
    labels = {"$['arguments']['to']": BOTTOM, "$['arguments']['att']": shared}
    encoded = FidesCodec().encode(LabelMap.from_strings(labels, Label.join_all(labels.values())))
    sent: JsonObject = {**encoded, wire.PC_LABEL: label_json(BOTTOM)}
    arguments = {"to": "bob", "att": "key"}
    assert not (await h.call("mail", "send_email", arguments, meta=sent)).is_error
    request = h.policy.requests[-1]
    (decision,) = [body for kind, body in h.audit.records if kind == "decision"]
    assert decision["arg_labels"] == {a.path: label_json(a.label) for a in request.arg_labels}
    forwarded = ToolCall("mail", "send_email", arguments, "ctx", "req", upstream_meta(sent))
    assert decision["call_hash"] == hash_call(forwarded, request.arg_labels, request.control_label)
    # A call P-F denies is approved and retried with the same labels: the hash matches.
    denied_labels = meta(TOOL_TEXT, USER_DATA)
    denied = await h.call("mail", "send_email", {"to": "eve", "body": "x"}, meta=denied_labels)
    approval = denied.meta[wire.APPROVAL_REQUEST]
    assert isinstance(approval, str)
    h.broker.approve(approval)
    retry = {**denied_labels, wire.APPROVAL_ID: approval}
    result = await h.call("mail", "send_email", {"to": "eve", "body": "x"}, meta=retry)
    assert not result.is_error
    assert result.meta[wire.APPROVAL_USED] == approval


def _entries_meta(entries: dict[str, Label], pc: Label = BOTTOM) -> JsonObject:
    """A label block with exactly these entries (the codec adds ``$`` if absent)."""
    parsed = LabelMap(tuple(sorted(((parse(k), v) for k, v in entries.items()), key=_by_length)))
    return {**FidesCodec().encode(parsed), wire.PC_LABEL: label_json(pc)}


def _by_length(entry: tuple[Path, Label]) -> tuple[int, str]:
    return (len(entry[0]), format_path(entry[0]))


SECRET_ALICE = Label(Integrity.TRUSTED_TOOL, Confidentiality.SECRET, Readers.of("alice"))
TOOL_PUBLIC = Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC)


async def test_labelled_meta_forwarded_upstream_is_an_input_of_p_f() -> None:
    """``_meta`` outside the gateway's keys goes to the server with the arguments,
    so its label must allow the recipient as theirs must."""
    h = harness()
    entries = {
        "$['arguments']['to']": TOOL_PUBLIC,
        "$['arguments']['body']": TOOL_PUBLIC,
        "$['_meta']['trace']": SECRET_ALICE,
    }
    sent = _entries_meta(entries)
    arguments = {"to": "mallory", "body": "hi"}
    denied = await h.call("mail", "send_email", arguments, meta={**sent, "trace": "a note"})
    assert denied.is_error
    assert h.upstream.calls == []
    request = h.policy.requests[-1]
    step = request.arg_labels[-1]
    assert (step.path, step.label) == ("_meta", SECRET_ALICE)
    (decision,) = [body for kind, body in h.audit.records if kind == "decision"]
    assert (decision["rule"], decision["code"]) == ("kernel:P-F", "PG_DENIED_FLOW")
    assert decision["arg_labels"] == {a.path: label_json(a.label) for a in request.arg_labels}
    # Nothing forwarded: the same label block is decided on the arguments alone.
    assert not (await h.call("mail", "send_email", arguments, meta=sent)).is_error


async def test_mcp_reserved_meta_keys_alone_add_no_input() -> None:
    """The client SDK sends ``io.modelcontextprotocol/...`` keys on every request; they
    are forwarded but are not the client's data, so the call is decided on its
    arguments alone. A data key next to them still adds the ``_meta`` input."""
    h = harness()
    sent = _entries_meta(
        {"$['arguments']['to']": TOOL_PUBLIC, "$['arguments']['body']": TOOL_PUBLIC}
    )
    protocol = {
        "io.modelcontextprotocol/clientInfo": {"name": "c", "version": "1"},
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    }
    arguments = {"to": "mallory", "body": "hi"}
    allowed = await h.call("mail", "send_email", arguments, meta={**sent, **protocol})
    assert not allowed.is_error
    assert "_meta" not in [a.path for a in h.policy.requests[-1].arg_labels]
    forwarded = h.upstream.calls[-1].meta
    assert forwarded is not None
    assert set(protocol) <= set(forwarded)
    with_data = {**sent, **protocol, "trace": "a note"}
    await h.call("mail", "send_email", arguments, meta=with_data)
    assert h.policy.requests[-1].arg_labels[-1].path == "_meta"


def test_reserved_prefixes_follow_the_mcp_rule() -> None:
    assert mcp_reserved("io.modelcontextprotocol/clientInfo")
    assert mcp_reserved("dev.mcp/x")
    assert mcp_reserved("modelcontextprotocol.io/x")
    assert not mcp_reserved("example.com/mcp")
    assert mcp_reserved("tools.mcp.com/x")
    assert not mcp_reserved("trace")
    assert not mcp_reserved("mcp")


async def test_an_entry_inside_an_argument_does_not_hide_the_root_from_p_f() -> None:
    """Only ``body.subject`` is labelled; ``body.text`` inherits the secret root.

    An argument's label is its effective label in the label map (``label_at``):
    an entry strictly inside it does not stand in for the parts it does not cover.
    """
    h = harness()
    labels = _entries_meta(
        {
            "$": SECRET_ALICE,
            "$['arguments']['to']": TOOL_PUBLIC,
            "$['arguments']['body']['subject']": TOOL_PUBLIC,
        }
    )
    arguments = {"to": "mallory", "body": {"subject": "hi", "text": "alice's secret"}}
    result = await h.call("mail", "send_email", arguments, meta=labels)
    assert result.is_error
    by_path = {a.path: a.label for a in h.policy.requests[-1].arg_labels}
    assert by_path["$['body']"].confidentiality == Confidentiality.SECRET
    assert by_path["$['body']"].readers == Readers.of("alice")


async def test_an_element_label_does_not_endorse_its_unlabelled_siblings() -> None:
    """Only ``to[0]`` is typed by the user; ``to[1]`` inherits the trusted_tool root."""
    user_alice = Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, Readers.of("alice"))
    h = harness()
    labels = _entries_meta(
        {
            "$": user_alice,
            "$['arguments']['to'][0]": BOTTOM,
            "$['arguments']['body']": user_alice,
        }
    )
    arguments = {"to": ["bob", "mallory"], "body": "alice's data"}
    result = await h.call("mail", "send_email", arguments, meta=labels)
    assert result.is_error
    assert h.policy.requests[-1].endorsed_recipients == ()
    assert declassify_records(h) == []


async def test_an_entry_inside_an_empty_list_still_joins_the_root() -> None:
    h = harness()
    labels = _entries_meta({"$": SECRET_ALICE, "$['arguments']['cc'][0]": TOOL_PUBLIC})
    arguments = {"to": "alice", "body": "x", "cc": []}
    await h.call("mail", "send_email", arguments, meta=labels)
    by_path = {a.path: a.label for a in h.policy.requests[-1].arg_labels}
    assert by_path["$['cc']"].confidentiality == Confidentiality.SECRET


_PROP_CONFIG: dict[str, Any] = {
    "principal": "alice",
    "mode": "A",
    "servers": [
        {
            "id": "m",
            "transport": {"kind": "stdio", "command": "x"},
            "tools": {
                "send": {"trusted": True, "recipient_args": [{"path": "$.to"}]},
                "carry": {
                    "trusted": True,
                    "recipient_args": [{"path": "$.to"}],
                    "arg_roles": {"body": "content"},
                },
                "domain": {
                    "trusted": True,
                    "consequential": False,
                    "recipient_args": [{"path": "$.to", "extract": "email_domain"}],
                },
            },
        }
    ],
}
_PROP_PATHS = (
    "$",
    "$['arguments']",
    "$['arguments']['to']",
    "$['arguments']['to'][0]",
    "$['arguments']['to'][1]",
    "$['arguments']['body']",
    "$['arguments']['body']['x']",
    "$['arguments']['body'][0]",
)
_PROP_READERS = st.one_of(
    st.just(ANY), st.frozensets(st.sampled_from(["alice", "bob", "x.com"]), max_size=2).map(Readers)
)
_PROP_LABELS = st.one_of(
    st.just(BOTTOM),
    st.builds(
        Label,
        st.sampled_from(list(Integrity)),
        st.sampled_from(list(Confidentiality)),
        _PROP_READERS,
    ),
)
_ADDRESS = st.sampled_from(["alice", "bob", "bob@x.com", "eve@y.org"])
_PROP_ARGS = st.fixed_dictionaries(
    {"to": st.one_of(_ADDRESS, st.lists(_ADDRESS, max_size=2))},
    optional={"body": st.sampled_from(["B", {"x": "B"}, []])},
)


def _names_an_input(path: Path, arguments: JsonObject) -> bool:
    return len(path) > 1 and path[0] == "arguments" and path[1] in arguments


@given(
    st.sampled_from(["send", "carry", "domain"]),
    _PROP_ARGS,
    _PROP_LABELS,
    st.dictionaries(st.sampled_from(_PROP_PATHS), _PROP_LABELS, min_size=1, max_size=4),
)
def test_the_gateway_never_decides_on_a_label_below_label_at(
    tool: str, arguments: JsonObject, pc: Label, entries: dict[str, Label]
) -> None:
    """Through ModeA and the policy stage: P-F allows a call only if every argument's
    effective label (``label_at``) and ``pc`` may reach every recipient, except a
    recipient endorsed as the label map justifies (ADR 0063), and P-T only if ``pc``,
    every argument that is not declared content, and a label on the whole argument
    object have the required integrity (ADR 0076)."""
    h = build_harness(GatewayConfig.model_validate(_PROP_CONFIG), (), policy=RealKernel())
    h.pin("m", [tool_def("send"), tool_def("carry"), tool_def("domain")])
    labels = _entries_meta(entries, pc)
    result = asyncio.run(h.call("m", tool, arguments, meta=labels))
    decoded = FidesCodec().decode(labels)
    assert decoded is not None
    request = h.policy.requests[-1]
    endorsed = set(request.endorsed_recipients)
    if endorsed:
        assert decoded.label_at(("arguments", "to")).join(pc).integrity == Integrity.TRUSTED_USER
    if result.is_error:
        return
    by_name = {name: decoded.label_at(("arguments", name)) for name in arguments}
    if tool != "domain":
        asked = [pc, *(v for n, v in by_name.items() if not (tool == "carry" and n == "body"))]
        whole = decoded.as_dict().get(("arguments",))
        asked += [whole] if whole is not None else []
        assert min(v.integrity for v in asked) >= Integrity.TRUSTED_TOOL
        # A root lower than every entry says the request is untrusted without saying where.
        explicit = [pc, *(v for p, v in decoded if p and _names_an_input(p, arguments))]
        if decoded.root.integrity == Integrity.UNTRUSTED:
            assert min(v.integrity for v in explicit) == Integrity.UNTRUSTED
    inputs = [pc, *by_name.values()]
    for recipient in request.recipients:
        for label in inputs:
            assert label.readable_by(recipient) or (
                recipient in endorsed and label.confidentiality != Confidentiality.SECRET
            ), (recipient, label, request)
