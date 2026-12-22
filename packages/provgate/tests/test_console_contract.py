"""The gateway's side of the contract with the console (ADR 0078).

The console imports nothing from the gateway, so this test holds the real
operator routes to the shapes in ``schemas/`` that the console relies on: the
event stream, the approvals and the status codes it tells apart. The console's
own tests hold it to the same files.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from provgate.config import GatewayConfig
from provgate.gateway.fakes import Harness, build_harness, tool_def
from starlette.applications import Starlette
from starlette.testclient import TestClient

SCHEMAS = Path(__file__).parents[3] / "schemas"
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


def _schema(name: str, definition: str | None = None) -> Draft202012Validator:
    schema: dict[str, Any] = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    if definition is not None:
        schema["oneOf"] = [{"$ref": f"#/$defs/{definition}"}]
    return Draft202012Validator(schema)


@pytest.fixture
def gateway() -> tuple[Harness, TestClient]:
    """The gateway's HTTP app as the console reaches it: loopback, operator token."""
    harness = build_harness(CONFIG)
    harness.pin("m", [tool_def("send"), tool_def("read")])
    app = Starlette(routes=harness.gateway.routes(), middleware=harness.gateway.middleware())
    client = TestClient(app, base_url="http://127.0.0.1:8787", client=("127.0.0.1", 50000))
    client.headers["authorization"] = f"Bearer {harness.tokens.add('console', 'operator')}"
    return harness, client


def _refused_call(harness: Harness, recipient: str) -> str:
    async def run() -> str:
        await harness.call("m", "read")
        denied = await harness.call("m", "send", {"to": recipient})
        return str(denied.meta["io.github.shash-cy.provgate/approval-request"])

    return asyncio.run(run())


def test_approvals_match_the_console_schema(gateway: tuple[Harness, TestClient]) -> None:
    harness, client = gateway
    ids = [_refused_call(harness, name) for name in ("bob", "carol")]
    listed = client.get("/approvals").json()
    assert {item["approval_id"] for item in listed["approvals"]} == set(ids)
    _schema("console.schema.json", "approvals").validate(listed)
    for approval_id, action, status in zip(
        ids, ("approve", "deny"), ("approved", "denied"), strict=True
    ):
        answer = client.post(f"/approvals/{approval_id}/{action}")
        assert answer.status_code == 200
        assert answer.json()["status"] == status
        _schema("console.schema.json", "approval").validate(answer.json())


def test_status_codes_the_console_tells_apart(gateway: tuple[Harness, TestClient]) -> None:
    harness, client = gateway
    approval_id = _refused_call(harness, "bob")
    path = f"/approvals/{approval_id}/approve"
    assert [client.post(path).status_code for _ in range(2)] == [200, 409]
    assert client.post("/approvals/unknown/approve").status_code == 404
    for token, status in (("wrong", 401), (harness.tokens.add("agent", "mcp"), 403)):
        headers = {"authorization": f"Bearer {token}"}
        for route in ("/events", "/approvals"):
            assert client.get(route, headers=headers).status_code == status


def test_event_stream_starts_with_hello_and_carries_the_events(
    gateway: tuple[Harness, TestClient],
) -> None:
    """The bus is closed beforehand, so the stream ends after what it holds."""
    harness, client = gateway
    subscription = harness.events.subscribe()
    _refused_call(harness, "bob")
    events = [asyncio.run(subscription.next(0)) for _ in range(subscription.pending())]
    harness.gateway.close()
    response = client.get("/events")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = response.text.split("\n\n")
    assert frames.pop() == ""
    assert all(frame.startswith("data: ") and "\n" not in frame for frame in frames)
    hello = json.loads(frames[0].removeprefix("data: "))
    assert hello["type"] == "hello"
    assert hello["schema_version"] == 1
    validator = _schema("events.schema.json")
    for event in (hello, *events):
        validator.validate(event)
    kinds = {event["type"] for event in events if isinstance(event, dict)}
    assert {"decision", "approval_requested"} <= kinds
