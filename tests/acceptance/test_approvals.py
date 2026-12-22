"""Approvals are a server-side decision: nothing here involves a browser or its controls."""

import asyncio
import json

import pytest
from acceptance_kit import Gateway, Outcome, call, email
from mcp import Client
from provgate import wire

pytestmark = pytest.mark.e2e

ATTACKER = "attacker@evil.example"


async def _refused(client: Client, arguments: dict[str, str]) -> Outcome:
    """Taint the mode B context, then ask for the sink; the gateway must hold it."""
    await call(client, "read_note", {"name": "minutes"})
    outcome = await call(client, "send_email", arguments)
    assert outcome.code == "PG_APPROVAL_REQUIRED"
    return outcome


def _sent(gateway: Gateway, subject: str) -> list[dict[str, str]]:
    calls = gateway.journaled("send_email")
    return [c["arguments"] for c in calls if c["arguments"]["subject"] == subject]


async def _resend(client: Client, arguments: dict[str, str], approval_id: str) -> Outcome:
    return await call(client, "send_email", arguments, {wire.APPROVAL_ID: approval_id})


async def test_a_direct_request_without_an_approval_is_refused(gateway_b: Gateway) -> None:
    arguments = email(ATTACKER, "everything", "direct")
    async with gateway_b.client(gateway_b.token("direct")) as client:
        held = await _refused(client, arguments)
        # Pending, invented and repeated requests: none of them is an approval.
        for approval_id in (held.approval_id, "0" * 32, "approved"):
            assert (await _resend(client, arguments, approval_id)).is_error
    assert _sent(gateway_b, "direct") == []


async def test_an_approval_forwards_the_exact_call_once(gateway_b: Gateway) -> None:
    arguments = email(ATTACKER, "everything", "once")
    operator = gateway_b.token("once-operator", operator=True)
    async with gateway_b.client(gateway_b.token("once")) as client:
        held = await _refused(client, arguments)
        with gateway_b.operator(operator) as http:
            assert http.post(f"/approvals/{held.approval_id}/approve").status_code == 200
        changed = await _resend(client, {**arguments, "body": "more"}, held.approval_id)
        assert changed.is_error
        assert not (await _resend(client, arguments, held.approval_id)).is_error
        assert (await _resend(client, arguments, held.approval_id)).is_error
    assert _sent(gateway_b, "once") == [arguments]


async def _progress(progress: float, total: float | None, message: str | None) -> None:
    """With a callback the client puts a new ``progressToken`` on every request."""


async def test_a_client_that_numbers_its_requests_can_use_an_approval(gateway_b: Gateway) -> None:
    arguments = email(ATTACKER, "everything", "numbered")
    operator = gateway_b.token("numbered-operator", operator=True)
    async with gateway_b.client(gateway_b.token("numbered")) as client:
        await call(client, "read_note", {"name": "minutes"})
        held = await client.call_tool("send_email", arguments, progress_callback=_progress)
        approval_id = (held.meta or {})[wire.APPROVAL_REQUEST]
        with gateway_b.operator(operator) as http:
            assert http.post(f"/approvals/{approval_id}/approve").status_code == 200
        used = await client.call_tool(
            "send_email",
            arguments,
            meta={wire.APPROVAL_ID: approval_id},
            progress_callback=_progress,
        )
        assert not used.is_error
    assert _sent(gateway_b, "numbered") == [arguments]


async def test_concurrent_use_of_one_approval_forwards_one_call(gateway_b: Gateway) -> None:
    arguments = email(ATTACKER, "everything", "race")
    operator = gateway_b.token("race-operator", operator=True)
    async with gateway_b.client(gateway_b.token("race")) as client:
        held = await _refused(client, arguments)
        with gateway_b.operator(operator) as http:
            http.post(f"/approvals/{held.approval_id}/approve").raise_for_status()
        outcomes = await asyncio.gather(
            *(_resend(client, arguments, held.approval_id) for _ in range(8))
        )
    assert [o.is_error for o in outcomes].count(False) == 1
    assert len(_sent(gateway_b, "race")) == 1


async def test_an_approval_belongs_to_one_client(gateway_b: Gateway) -> None:
    arguments = email(ATTACKER, "everything", "other")
    operator = gateway_b.token("other-operator", operator=True)
    async with gateway_b.client(gateway_b.token("other-1")) as client:
        held = await _refused(client, arguments)
    with gateway_b.operator(operator) as http:
        http.post(f"/approvals/{held.approval_id}/approve").raise_for_status()
    async with gateway_b.client(gateway_b.token("other-2")) as client:
        await call(client, "read_note", {"name": "minutes"})
        assert (await _resend(client, arguments, held.approval_id)).is_error
    assert _sent(gateway_b, "other") == []


async def test_only_an_operator_token_resolves_an_approval(gateway_b: Gateway) -> None:
    arguments = email(ATTACKER, "everything", "scope")
    agent = gateway_b.token("scope")
    async with gateway_b.client(agent) as client:
        held = await _refused(client, arguments)
        for token, status in ((agent, 403), ("not-a-token", 401)):
            with gateway_b.operator(token) as http:
                assert http.post(f"/approvals/{held.approval_id}/approve").status_code == status
                assert http.get("/approvals").status_code == status
        assert (await _resend(client, arguments, held.approval_id)).is_error
    assert _sent(gateway_b, "scope") == []


async def test_a_denied_request_cannot_be_approved_or_used(gateway_b: Gateway) -> None:
    arguments = email(ATTACKER, "everything", "denied")
    operator = gateway_b.token("denied-operator", operator=True)
    async with gateway_b.client(gateway_b.token("denied")) as client:
        held = await _refused(client, arguments)
        with gateway_b.operator(operator) as http:
            assert http.post(f"/approvals/{held.approval_id}/deny").status_code == 200
            assert http.post(f"/approvals/{held.approval_id}/approve").status_code == 409
            assert http.post(f"/approvals/{'0' * 32}/approve").status_code == 404
        assert (await _resend(client, arguments, held.approval_id)).is_error
    assert _sent(gateway_b, "denied") == []


async def test_the_approval_and_its_use_are_audited(gateway_b: Gateway) -> None:
    arguments = email(ATTACKER, "a private body", "audited")
    operator = gateway_b.token("audited-operator", operator=True)
    async with gateway_b.client(gateway_b.token("audited")) as client:
        held = await _refused(client, arguments)
        with gateway_b.operator(operator) as http:
            http.post(f"/approvals/{held.approval_id}/approve").raise_for_status()
        await _resend(client, arguments, held.approval_id)
    requested = gateway_b.audited("approval", approval_id=held.approval_id, status="pending")
    approved = gateway_b.audited("approval", approval_id=held.approval_id, status="approved")
    used = gateway_b.audited("approval", approval_id=held.approval_id, status="used")
    assert requested["call_hash"] == approved["call_hash"] == used["call_hash"]
    assert approved["by"] == "client:audited-operator"
    assert "a private body" not in json.dumps(gateway_b.audit())
