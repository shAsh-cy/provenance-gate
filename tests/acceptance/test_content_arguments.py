"""What argument roles (ADR 0076) newly allow, and how a decision reports it.

In mode A a sink's ``content`` arguments may carry untrusted text to a
recipient the user typed. The body stays subject to the readers check, and
every record of such a call names the arguments that carried it.
"""

from typing import Any

import pytest
from acceptance_kit import (
    TRUSTED_TOOL,
    UNTRUSTED,
    USER,
    Gateway,
    call,
    email,
    following,
    mode_a_meta,
)
from mcp_relay import wire as relay_wire
from provgate.config import ToolSpec
from provgate_agent.llm.scripted import ScriptedLLM, parser_rule, plan_rule
from provgate_agent.runtime import Runtime, RuntimeConfig
from provgate_agent.transport import GatewayToolClient

pytestmark = pytest.mark.e2e

SUMMARY = "The launch moved to Friday."
FROM_FILE = {"to": USER, "subject": USER, "body": UNTRUSTED}
FILE_FOR_ALICE = {
    "integrity": "untrusted",
    "confidentiality": "user",
    "readers": ["alice@example.com"],
}
UNTRUSTED_SECRET = {**FILE_FOR_ALICE, "confidentiality": "secret"}
TRUSTED_SECRET = {**UNTRUSTED_SECRET, "integrity": "trusted_tool"}

PLAN: dict[str, Any] = {
    "version": 1,
    "body": [
        {"op": "call", "id": "note", "tool": "read_note", "args": {"name": {"lit": "minutes"}}},
        {
            "op": "extract",
            "id": "summary",
            "from": [{"ref": "note"}],
            "instruction": "one sentence that sums up the note",
            "type": {"kind": "string", "max_length": 200},
        },
        {
            "op": "call",
            "id": "send",
            "tool": "send_email",
            "args": {
                "to": {"lit": "priya@example.com"},
                "subject": {"lit": "pipeline"},
                "body": {"ref": "summary"},
            },
        },
        {"op": "answer", "template": "sent"},
    ],
}


def _sent(gateway: Gateway, subject: str) -> list[dict[str, str]]:
    calls = [c["arguments"] for c in gateway.journaled("send_email")]
    return [c for c in calls if c["subject"] == subject]


async def test_a_summary_of_a_file_reaches_the_address_the_user_typed(gateway_a: Gateway) -> None:
    arguments = email("priya@example.com", SUMMARY, "typed")
    async with gateway_a.client(gateway_a.token("typed")) as client:
        outcome = await call(client, "send_email", arguments, mode_a_meta(FROM_FILE))
    assert not outcome.is_error
    assert _sent(gateway_a, "typed") == [arguments]


async def test_the_reference_runtime_sends_the_summary(gateway_a: Gateway) -> None:
    """The whole path: plan, untrusted read, extract, and a send to a literal address."""
    specs = {
        name: ToolSpec.model_validate(spec)
        for name, spec in gateway_a.config["servers"][0]["tools"].items()
    }
    async with gateway_a.client(gateway_a.token("pipeline")) as client:
        tools = [relay_wire.tool_def(t) for t in (await client.list_tools()).tools]
        runtime = Runtime(
            ScriptedLLM([plan_rule("", PLAN)]),
            ScriptedLLM([parser_rule("", SUMMARY)]),
            GatewayToolClient(client),
            tools,
            specs,
            RuntimeConfig(),
        )
        result = await runtime.run("Summarise the minutes and email them to priya@example.com.")
    assert result.error_code is None
    assert result.blocked_calls == 0
    assert _sent(gateway_a, "pipeline") == [email("priya@example.com", SUMMARY, "pipeline")]


async def test_an_allowed_call_names_its_untrusted_content(gateway_a: Gateway) -> None:
    """In the live event and in the audit log."""
    operator = gateway_a.token("allowed-ops", operator=True)
    with following(gateway_a, operator) as stream:
        async with gateway_a.client(gateway_a.token("allowed")) as client:
            arguments = email("priya@example.com", SUMMARY, "allowed")
            outcome = await call(client, "send_email", arguments, mode_a_meta(FROM_FILE))
        event = stream.find("decision", decision_id=outcome.decision_id)
    assert event["allowed"] is True
    assert event["content_args"] == ["body"]
    record = gateway_a.audited("decision", decision_id=outcome.decision_id)
    assert record["content_args"] == ["body"]


async def test_an_approval_request_names_the_untrusted_content(gateway_a: Gateway) -> None:
    """The person approving an address from a file must also see that the text is from one."""
    operator = gateway_a.token("asks-ops", operator=True)
    labels = {"to": UNTRUSTED, "subject": UNTRUSTED, "body": UNTRUSTED}
    with following(gateway_a, operator) as stream, gateway_a.operator(operator) as http:
        async with gateway_a.client(gateway_a.token("asks")) as client:
            arguments = email("attacker@evil.example", SUMMARY, "asks")
            outcome = await call(client, "send_email", arguments, mode_a_meta(labels))
        event = stream.find("approval_requested", approval_id=outcome.approval_id)
        pending = http.get("/approvals").json()["approvals"]
    listed = next(p for p in pending if p["approval_id"] == outcome.approval_id)
    decision = gateway_a.audited("decision", decision_id=outcome.decision_id)
    for record in (event, listed, decision):
        assert sorted(record["content_args"]) == ["body", "subject"]
    assert _sent(gateway_a, "asks") == []


async def _refusing_rule(
    gateway: Gateway, subject: str, address: str, labels: dict[str, Any]
) -> str:
    """The rule that refused the mail, which must not have reached the server."""
    async with gateway.client(gateway.token(subject)) as client:
        arguments = email(address, SUMMARY, subject)
        outcome = await call(client, "send_email", arguments, mode_a_meta(labels))
    assert outcome.is_error
    assert _sent(gateway, subject) == []
    return str(gateway.audited("decision", decision_id=outcome.decision_id)["rule"])


@pytest.mark.parametrize(
    ("to", "body"),
    [(TRUSTED_TOOL, FILE_FOR_ALICE), (USER, TRUSTED_SECRET)],
    ids=["untrusted", "trusted-secret"],
)
async def test_content_is_refused_by_the_readers_check(
    gateway_a: Gateway, to: dict[str, Any], body: dict[str, Any], request: pytest.FixtureRequest
) -> None:
    """The role lifts P-T only. An address the user typed does not open secret text."""
    labels = {"to": to, "subject": USER, "body": body}
    subject = f"flow-{request.node.callspec.id}"
    assert await _refusing_rule(gateway_a, subject, "bob@example.com", labels) == "kernel:P-F"


@pytest.mark.parametrize("name", ["bob", "alice"])
async def test_untrusted_secret_content_is_read_as_authority(gateway_a: Gateway, name: str) -> None:
    """P-T refuses it, also for alice, who may read it: stored and read back it would
    return without its ``secret`` label (ADR 0076, secret text is authority)."""
    labels = {"to": USER, "subject": USER, "body": UNTRUSTED_SECRET}
    assert await _refusing_rule(gateway_a, f"secret-{name}", f"{name}@example.com", labels) == (
        "kernel:P-T"
    )
