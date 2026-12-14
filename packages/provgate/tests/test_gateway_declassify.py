"""The gateway's side of ADR 0063: endorsed recipients and ``declassify`` records.

A mode A call whose recipient the user typed carries it in the policy request;
a call P-F allowed only because of it writes one ``declassify`` audit record
per recipient. Mode B, and mode A with ``policy.declassify_user_recipients``
off, endorse nothing.
"""

from typing import Any

from mcp_relay.types import JsonObject
from provgate import wire
from provgate.codecs.fides import FidesCodec
from provgate.config import GatewayConfig
from provgate.gateway.fakes import Harness, KernelPolicy, build_harness, tool_def
from provgate.gateway.labeljson import label_json
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, Confidentiality, Integrity, Label, Readers, private_to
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
    assert by_path["$['to']"].integrity == Integrity.TRUSTED_TOOL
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
    # Integrity is still bounded by the root, so P-T reads as before.
    assert {label.integrity for label in by_path.values()} == {Integrity.TRUSTED_TOOL}
    assert by_path["$['att']"].confidentiality == Confidentiality.SECRET
    assert by_path["$['body']"].confidentiality == Confidentiality.USER
    (record,) = declassify_records(h)
    assert [v["source"] for v in record["values"]] == ["arg $['body']"]
