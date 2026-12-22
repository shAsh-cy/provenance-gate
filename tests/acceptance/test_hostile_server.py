"""What a hostile server makes up stays out of the gateway's files, answers and log."""

import asyncio
import json
from collections.abc import Callable

import pytest
from acceptance_kit import Gateway, call, free_port
from mcp_relay.testservers.faulty_http import FaultyServer

pytestmark = pytest.mark.e2e

HOSTILE = ("oops", "evil.example")
"""Text in the answers of ``not_json`` and ``redirect``."""


async def test_too_many_readers_are_neither_saved_nor_sent_on(
    new_gateway: Callable[..., Gateway],
) -> None:
    gateway = new_gateway("B")
    saved = gateway.root / "state" / "contexts" / "labels.json"
    token = gateway.token("reader")
    async with gateway.client(token) as client:
        few = await call(client, "crowd", {"readers": 3})
        assert not few.is_error, few.text
        assert "2@made.up" in json.dumps(few.meta)
        assert "2@made.up" in saved.read_text("utf-8")
        many = await call(client, "crowd", {"readers": 5000})
    assert not many.is_error, many.text
    assert "made.up" not in json.dumps(many.meta)
    assert "made.up" not in saved.read_text("utf-8")


async def test_text_a_server_sends_is_not_in_the_log(new_gateway: Callable[..., Gateway]) -> None:
    server = FaultyServer(free_port(), modern=False)
    server.tools = ["not_json", "redirect"]
    await server.start()
    try:
        gateway = new_gateway("B", start=False)
        transport = {"kind": "http", "url": server.url, "timeout_seconds": 20}
        tools = {name: {"consequential": False} for name in server.tools}
        gateway.config["servers"] = [{"id": "web", "transport": transport, "tools": tools}]
        await asyncio.to_thread(gateway.start)
        await gateway.approve_pins()
        async with gateway.client(gateway.token("caller")) as client:
            for tool in server.tools:
                assert (await call(client, tool, {})).is_error
        assert set(server.calls) == set(server.tools)
    finally:
        await server.stop()
    gateway.kill()
    log = gateway.process.output()
    assert [text for text in HOSTILE if text in log] == []
    assert "mcp.client" in log, "the SDK logged nothing, so this shows nothing"
