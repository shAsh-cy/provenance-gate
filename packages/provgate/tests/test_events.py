"""Event bus bounds and event shapes against schemas/events.schema.json."""

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from mcp_relay.types import JsonObject
from provgate.clock import ManualClock
from provgate.config import GatewayConfig
from provgate.gateway.events import CLOSED, EventBus, TooManySubscribersError
from provgate.gateway.fakes import build_harness, tool_def
from provgate.ports import PinStatus, ToolChange

SCHEMA = json.loads(
    (Path(__file__).parents[3] / "schemas" / "events.schema.json").read_text(encoding="utf-8")
)
VALIDATOR = Draft202012Validator(SCHEMA)


def test_publish_without_subscribers_is_a_no_op() -> None:
    bus = EventBus(ManualClock())
    bus.publish("heartbeat", {})
    assert bus.peek("heartbeat", {})["seq"] == 0


async def test_queue_drops_oldest_and_counts() -> None:
    bus = EventBus(ManualClock(), queue_size=2)
    subscription = bus.subscribe()
    for _ in range(5):
        bus.publish("heartbeat", {})
    assert subscription.dropped == 3
    seqs = [(await subscription.next(0))["seq"] for _ in range(2)]  # type: ignore[index]
    assert seqs == [4, 5]


async def test_next_times_out_and_close_ends_stream() -> None:
    bus = EventBus(ManualClock())
    subscription = bus.subscribe()
    assert await subscription.next(0.01) is None
    bus.publish("context_reset", {"context_id": "c"})
    bus.close()
    event = await subscription.next(1)
    assert isinstance(event, dict)
    assert event["type"] == "context_reset"
    assert await subscription.next(1) is CLOSED
    late = bus.subscribe()
    assert await late.next(1) is CLOSED


def test_subscriber_bound() -> None:
    bus = EventBus(ManualClock(), max_subscribers=1)
    subscription = bus.subscribe()
    with pytest.raises(TooManySubscribersError):
        bus.subscribe()
    bus.unsubscribe(subscription)
    bus.unsubscribe(subscription)
    assert bus.subscriber_count() == 0
    bus.subscribe()


_CONFIG = GatewayConfig.model_validate(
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


async def test_every_event_type_matches_the_schema() -> None:
    h = build_harness(_CONFIG)
    subscription = h.events.subscribe()
    h.pin("m", [tool_def("send"), tool_def("read")])
    await h.call("m", "read")
    denied = await h.call("m", "send", {"to": "bob"})
    approval_id = str(denied.meta["io.github.shash-cy.provgate/approval-request"])
    approved = h.broker.approve(approval_id)
    h.gateway.recorder.approval_resolved(approval_id, approved.status, approved.call_hash)
    h.gateway.context_control.reset("ctx")
    h.broker.auto_deny = True
    await h.call("m", "send", {"to": "carol"})
    h.gateway.recorder.pin(
        PinStatus("m", "changed", False, (ToolChange("send", "changed", ("description",)),))
    )
    events: list[JsonObject] = []
    while subscription.pending():
        item = await subscription.next(0)
        assert isinstance(item, dict)
        events.append(item)
    hello = h.events.peek("hello", {"gateway_version": "x", "schema_version": 1, "mode": "B"})
    events += [hello, h.events.peek("heartbeat", {})]
    for event in events:
        VALIDATOR.validate(event)
    kinds = {e["type"] for e in events}
    assert kinds == {
        "decision",
        "label",
        "approval_requested",
        "approval_resolved",
        "context_reset",
        "hello",
        "heartbeat",
    }
    seqs = [e["seq"] for e in events[:-2]]
    assert seqs == sorted(seqs)
    assert "pin" in h.audit.kinds()
