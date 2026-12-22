"""A request that nobody answers ends on its own, for the operator and for the page."""

import json
import time
from collections.abc import Callable, Iterator

import httpx
import pytest
from acceptance_kit import Gateway, call, email
from provgate import wire

pytestmark = pytest.mark.e2e

TTL = 3.0


def _next(lines: Iterator[str], kind: str) -> dict[str, object]:
    for line in lines:
        if line.startswith("data: "):
            event: dict[str, object] = json.loads(line[6:])
            if event["type"] == kind:
                return event
    raise AssertionError(f"the stream ended before {kind}")


async def test_an_unanswered_request_is_announced_as_expired(
    new_gateway: Callable[..., Gateway],
) -> None:
    gateway = new_gateway("B", approvals={"per_minute": 1000, "ttl_seconds": TTL})
    operator, agent = gateway.token("ops", operator=True), gateway.token("agent")
    arguments = email("attacker@evil.example", "everything", "expiry")
    with (
        gateway.operator(operator) as http,
        http.stream("GET", "/events", timeout=httpx.Timeout(30)) as stream,
    ):
        lines = stream.iter_lines()
        async with gateway.client(agent) as client:
            await call(client, "read_note", {"name": "minutes"})
            held = await call(client, "send_email", arguments)
        requested = _next(lines, "approval_requested")
        assert requested["approval_id"] == held.approval_id
        # From here on nothing asks the gateway for anything.
        ended = _next(lines, "approval_resolved")
        late = time.time() - float(str(requested["expires_at"]))
        assert (ended["approval_id"], ended["status"]) == (held.approval_id, "expired")
        assert float(str(ended["ts"])) >= float(str(requested["expires_at"])) - 0.05
        assert late < 2
        assert http.get("/approvals").json()["approvals"] == []
        assert http.post(f"/approvals/{held.approval_id}/approve").status_code == 409
    gateway.audited("approval", approval_id=held.approval_id, status="expired", by="gateway")
    outcomes = [r["body"] for r in gateway.audit() if r["kind"] == "approval" and "by" in r["body"]]
    assert [body["status"] for body in outcomes] == ["expired"]
    async with gateway.client(agent) as client:
        again = await call(client, "send_email", arguments, {wire.APPROVAL_ID: held.approval_id})
        assert again.is_error
        assert again.approval_id != held.approval_id


async def test_a_restarted_gateway_lists_no_earlier_request(
    new_gateway: Callable[..., Gateway],
) -> None:
    gateway = new_gateway("B", approvals={"per_minute": 1000, "ttl_seconds": 60.0})
    operator = gateway.token("ops", operator=True)
    async with gateway.client(gateway.token("agent")) as client:
        await call(client, "read_note", {"name": "minutes"})
        held = await call(client, "send_email", email("attacker@evil.example", "x", "restart"))
    gateway.process.signal(15)
    gateway.process.wait(30)
    gateway.start()
    with gateway.operator(operator) as http:
        assert http.get("/approvals").json()["approvals"] == []
        assert http.post(f"/approvals/{held.approval_id}/approve").status_code == 404
    assert gateway.audit_ok()
