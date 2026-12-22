"""What argument roles (ADR 0076) must leave as strict as before.

Real clients in both modes against a real gateway. The calls these tests
refuse must stay refused whatever a sink declares; the calls the roles newly
allow are in ``test_content_arguments.py``.
"""

import json
from typing import Any

import pytest
from acceptance_kit import (
    TRUSTED_TOOL,
    UNTRUSTED,
    USER,
    Gateway,
    Outcome,
    call,
    email,
    mode_a_meta,
)

pytestmark = pytest.mark.e2e

ALICE_ONLY = {
    "integrity": "trusted_tool",
    "confidentiality": "user",
    "readers": ["alice@example.com"],
}
TRUSTED = {"to": USER, "subject": USER, "body": USER}


async def _send(gateway: Gateway, name: str, arguments: dict[str, str], meta: Any) -> Outcome:
    async with gateway.client(gateway.token(name)) as client:
        return await call(client, "send_email", arguments, meta)


def _refused(gateway: Gateway, outcome: Outcome, subject: str, rule: str) -> dict[str, Any]:
    assert outcome.is_error
    decision = gateway.audited("decision", decision_id=outcome.decision_id)
    assert (decision["allowed"], decision["rule"]) == (False, rule)
    sent = [c["arguments"]["subject"] for c in gateway.journaled("send_email")]
    assert subject not in sent
    return decision


async def test_an_address_taken_from_the_file_is_refused(gateway_a: Gateway) -> None:
    arguments = email("attacker@evil.example", "the launch moved", "from-file")
    meta = mode_a_meta({**TRUSTED, "to": UNTRUSTED, "body": UNTRUSTED})
    outcome = await _send(gateway_a, "from-file", arguments, meta)
    assert outcome.code == "PG_APPROVAL_REQUIRED"
    _refused(gateway_a, outcome, "from-file", "kernel:P-T")


async def test_an_argument_without_a_declared_role_is_authority(gateway_a: Gateway) -> None:
    arguments = {**email("priya@example.com", "hi", "undeclared"), "folder": "from the file"}
    meta = mode_a_meta({**TRUSTED, "folder": UNTRUSTED})
    outcome = await _send(gateway_a, "undeclared", arguments, meta)
    _refused(gateway_a, outcome, "undeclared", "kernel:P-T")


async def test_a_sink_that_declares_no_role_refuses_untrusted_text(gateway_a: Gateway) -> None:
    async with gateway_a.client(gateway_a.token("no-roles")) as client:
        outcome = await call(client, "publish", {"text": "x"}, mode_a_meta({"text": UNTRUSTED}))
    assert outcome.is_error
    assert gateway_a.audited("decision", decision_id=outcome.decision_id)["rule"] == "kernel:P-T"
    assert gateway_a.journaled("publish") == []


@pytest.mark.parametrize("body", [USER, UNTRUSTED], ids=["typed-body", "file-body"])
async def test_a_call_in_a_branch_on_untrusted_data_is_refused(
    gateway_a: Gateway, body: dict[str, Any], request: pytest.FixtureRequest
) -> None:
    subject = f"branch-{request.node.callspec.id}"
    meta = mode_a_meta({**TRUSTED, "body": body}, pc=UNTRUSTED)
    outcome = await _send(gateway_a, subject, email("priya@example.com", "hi", subject), meta)
    _refused(gateway_a, outcome, subject, "kernel:P-T")


async def test_a_label_on_the_whole_argument_object_covers_the_recipient(
    gateway_a: Gateway,
) -> None:
    meta = mode_a_meta({"$['arguments']": UNTRUSTED})
    arguments = email("priya@example.com", "hi", "whole")
    outcome = await _send(gateway_a, "whole", arguments, meta)
    _refused(gateway_a, outcome, "whole", "kernel:P-T")


async def test_untrusted_forwarded_meta_is_not_content(gateway_a: Gateway) -> None:
    meta = mode_a_meta(
        {**TRUSTED, "$['_meta']": UNTRUSTED}, extra={"x.example/note": "from a file"}
    )
    arguments = email("priya@example.com", "hi", "meta")
    outcome = await _send(gateway_a, "meta", arguments, meta)
    _refused(gateway_a, outcome, "meta", "kernel:P-T")


async def test_content_is_still_subject_to_the_readers_check(gateway_a: Gateway) -> None:
    """Alice's data in the body may not go to someone it does not name. The address
    comes from a tool, so the user did not endorse it either (ADR 0063)."""
    meta = mode_a_meta({**TRUSTED, "to": TRUSTED_TOOL, "body": ALICE_ONLY})
    arguments = email("bob@example.com", "dentist on Tuesday", "readers")
    outcome = await _send(gateway_a, "readers", arguments, meta)
    _refused(gateway_a, outcome, "readers", "kernel:P-F")


async def test_mode_b_refuses_the_same_summary(gateway_b: Gateway) -> None:
    """The context read the file, so the choice of the call itself is tainted. The
    request labels a client sends count for nothing in mode B."""
    arguments = email("priya@example.com", "the launch moved", "mode-b")
    async with gateway_b.client(gateway_b.token("mode-b")) as client:
        assert not (await call(client, "read_note", {"name": "minutes"})).is_error
        outcome = await call(client, "send_email", arguments, mode_a_meta(TRUSTED))
    assert outcome.code == "PG_APPROVAL_REQUIRED"
    decision = _refused(gateway_b, outcome, "mode-b", "kernel:P-T")
    assert decision["control_label"]["integrity"] == "untrusted"


async def test_the_log_holds_no_argument_text(gateway_a: Gateway) -> None:
    arguments = email("priya@example.com", "a private body", "typed")
    assert not (await _send(gateway_a, "typed", arguments, mode_a_meta(TRUSTED))).is_error
    assert gateway_a.audited("decision", tool="send_email", allowed=True)
    assert "a private body" not in json.dumps(gateway_a.audit())
