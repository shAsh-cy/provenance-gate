"""An approval that runs out is announced when it does, once, whoever is looking.

``tests/acceptance/test_approval_expiry.py`` has the same with real processes.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from mcp_relay.types import ToolCall
from provgate import wire
from provgate.approvals.broker import ApprovalBrokerImpl
from provgate.audit.writer import AuditClosedError
from provgate.clock import ManualClock, SystemClock
from provgate.config import ApprovalConfig, GatewayConfig
from provgate.gateway.events import EventBus
from provgate.gateway.expiry import ExpiryWatch
from provgate.gateway.fakes import Harness, RecordingAudit, build_harness, tool_def
from provgate.gateway.recorder import Recorder
from provgate.ports import ApprovalRequest, Decision
from provgate.secrets.redactor import Redactor
from starlette.applications import Starlette
from starlette.testclient import TestClient

TTL = 0.2
CONFIG = GatewayConfig.model_validate(
    {
        "servers": [
            {
                "id": "m",
                "transport": {"kind": "stdio", "command": "x"},
                "tools": {
                    "send": {"recipient_args": [{"path": "$.to"}]},
                    "read": {"consequential": False},
                },
            }
        ]
    }
)


class Watched:
    """The real broker on the real clock, with a watch and what it reported."""

    def __init__(self, max_pending: int = 1024) -> None:
        clock = SystemClock()
        config = ApprovalConfig(ttl_seconds=TTL, per_minute=2000)
        self.audit, bus = RecordingAudit(), EventBus(clock, queue_size=5000)
        self.broker = ApprovalBrokerImpl(clock, config, max_pending)
        self.watch = ExpiryWatch(self.broker, Recorder(self.audit, bus, Redactor(())))
        self._events = bus.subscribe()
        self._made = 0

    def request(self) -> ApprovalRequest:
        self._made += 1
        call = ToolCall("m", "send", {"n": self._made}, "ctx", "r")
        request = self.broker.request(f"hash{self._made}", call, Decision(False, "kernel:P-T"))
        self.watch.watch()
        return request

    async def ended(self) -> list[str]:
        """The ids announced as expired so far; the audit log must agree."""
        found = []
        while self._events.pending():
            event = await self._events.next(0)
            assert isinstance(event, dict)
            assert (event["type"], event["status"]) == ("approval_resolved", "expired")
            found.append(str(event["approval_id"]))
        bodies = [body for _, body in self.audit.records]
        self.audit.records.clear()
        assert [body["approval_id"] for body in bodies] == found
        assert {(b["status"], b["by"]) for b in bodies} <= {("expired", "gateway")}
        return found


async def test_an_expiry_is_announced_without_any_further_request() -> None:
    watched = Watched()
    waiting, approved, denied = (watched.request() for _ in range(3))
    watched.broker.approve(approved.approval_id)
    watched.broker.deny(denied.approval_id)
    await asyncio.sleep(TTL / 2)
    assert await watched.ended() == []
    await asyncio.sleep(TTL)
    assert await watched.ended() == [waiting.approval_id, approved.approval_id]
    later = watched.request()  # the timer is set again
    await asyncio.sleep(TTL * 1.5)
    assert await watched.ended() == [later.approval_id]


async def test_many_requests_at_different_times_each_end_once() -> None:
    watched = Watched()
    ids = []
    for _ in range(4):
        ids += [watched.request().approval_id for _ in range(100)]
        await asyncio.sleep(TTL / 8)
    await asyncio.sleep(TTL * 1.5)
    assert await watched.ended() == ids


async def test_a_request_dropped_to_make_room_ends_too() -> None:
    watched = Watched(max_pending=2)
    ids = [watched.request().approval_id for _ in range(3)]
    assert await watched.ended() == ids[:1]


async def test_a_closed_gateway_announces_nothing() -> None:
    watched = Watched()
    watched.request()
    watched.watch.close()
    watched.request()
    await asyncio.sleep(TTL * 1.5)
    assert await watched.ended() == []


@pytest.mark.parametrize("failure", [AuditClosedError(), OSError("full"), MemoryError()])
async def test_a_failure_neither_stops_the_watch_nor_loses_the_rest(
    monkeypatch, caplog, failure
) -> None:
    watched = Watched()
    lost, kept = watched.request(), watched.request()
    append = watched.audit.append
    with monkeypatch.context() as broken:

        def fails_once(kind: Any, body: Any) -> Any:
            if body["approval_id"] == lost.approval_id:
                raise failure
            return append(kind, body)

        broken.setattr(watched.audit, "append", fails_once)
        time.sleep(TTL * 1.2)  # both are due when the timer fires
        await asyncio.sleep(TTL * 1.5)
    assert f"this was not announced ({type(failure).__name__})" in caplog.text
    assert await watched.ended() == [kept.approval_id]
    later = watched.request()
    await asyncio.sleep(TTL * 1.5)
    assert await watched.ended() == [later.approval_id]


def test_a_new_event_loop_gets_its_own_timer() -> None:
    watched = Watched()

    async def request() -> str:
        return watched.request().approval_id

    ids = [asyncio.run(request())]

    async def wait() -> list[str]:
        ids.append(await request())
        await asyncio.sleep(TTL * 1.5)
        return await watched.ended()

    assert asyncio.run(wait()) == ids


# ---- the operator routes ------------------------------------------------------------


@pytest.fixture
def served() -> tuple[Harness, TestClient, Any]:
    harness = build_harness(CONFIG)
    harness.pin("m", [tool_def("send"), tool_def("read")])
    app = Starlette(routes=harness.gateway.routes(), middleware=harness.gateway.middleware())
    client = TestClient(app, base_url="http://127.0.0.1:8787", client=("127.0.0.1", 50000))
    client.headers["authorization"] = f"Bearer {harness.tokens.add('ops', 'operator')}"
    return harness, client, harness.events.subscribe()


def _waiting(harness: Harness) -> str:
    async def run() -> str:
        await harness.call("m", "read")
        denied = await harness.call("m", "send", {"to": "bob"})
        return str(denied.meta[wire.APPROVAL_REQUEST])

    return asyncio.run(run())


async def test_a_denied_call_starts_the_timer(served) -> None:
    """Through the policy stage: nothing here calls the watch or an operator route."""
    harness, _, events = served
    harness.broker.ttl = 0.05
    await harness.call("m", "read")
    denied = await harness.call("m", "send", {"to": "bob"})
    harness.clock.advance(1)
    async with asyncio.timeout(5):
        while (event := await events.next(5))["type"] != "approval_resolved":
            pass
    assert event["approval_id"] == denied.meta[wire.APPROVAL_REQUEST]
    assert event["status"] == "expired"


def _outcomes(harness: Harness, events: Any) -> list[str]:
    async def drain() -> list[Any]:
        return [await events.next(0) for _ in range(events.pending())]

    sent = [e["status"] for e in asyncio.run(drain()) if e["type"] == "approval_resolved"]
    bodies = [body for kind, body in harness.audit.records if kind == "approval" and "by" in body]
    assert [body["status"] for body in bodies] == sent
    return sent


@pytest.mark.parametrize("answer", ["approve", "deny"])
def test_an_answer_that_comes_too_late_loses_to_the_expiry(served, answer: str) -> None:
    harness, client, events = served
    approval_id = _waiting(harness)
    clock: ManualClock = harness.clock
    clock.advance(harness.broker.ttl)
    for _ in range(2):
        refused = client.post(f"/approvals/{approval_id}/{answer}")
        assert (refused.status_code, refused.json()) == (409, {"error": "approval_not_pending"})
    assert _outcomes(harness, events) == ["expired"]


def test_an_answer_just_in_time_wins(served) -> None:
    harness, client, events = served
    approval_id = _waiting(harness)
    harness.clock.advance(harness.broker.ttl - 0.001)
    assert client.post(f"/approvals/{approval_id}/deny").status_code == 200
    harness.clock.advance(1)
    client.get("/approvals")
    assert _outcomes(harness, events) == ["denied"]


def test_the_list_leaves_expired_requests_out_and_announces_them(served) -> None:
    harness, client, events = served
    approval_id = _waiting(harness)
    assert [a["approval_id"] for a in client.get("/approvals").json()["approvals"]] == [approval_id]
    harness.clock.advance(harness.broker.ttl)
    for _ in range(2):
        assert client.get("/approvals").json() == {"approvals": []}
    assert _outcomes(harness, events) == ["expired"]
