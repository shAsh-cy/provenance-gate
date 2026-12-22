"""A stdio client gets the list although one server is slow, and is told when it arrives."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import mcp_types
import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

pytestmark = [pytest.mark.slow, pytest.mark.e2e]

RELAY = """
import asyncio, sys
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.server import RelayServer
from mcp_relay.transports import StdioUpstream

def server(name, frozen):
    env = [("FAULTY_JOURNAL", f"{sys.argv[1]}/{name}")]
    if frozen:
        env.append(("FAULTY_FROZEN", sys.argv[2]))
    args = ["-m", "mcp_relay.testservers.faulty_stdio"]
    return StdioUpstream(name, sys.executable, args, env=env)

relay = RelayServer(UpstreamRegistry([server("good", False), server("slow", True)]), [])
asyncio.run(relay.serve_stdio())
"""


async def test_a_stdio_client_is_told_when_a_slow_server_arrives(tmp_path: Path) -> None:
    frozen = tmp_path / "frozen"
    frozen.touch()
    told = asyncio.Event()

    async def handle(message: object) -> None:
        if isinstance(message, mcp_types.ToolListChangedNotification):
            told.set()

    server = StdioServerParameters(
        command=sys.executable,
        args=["-c", RELAY, str(tmp_path), str(frozen)],
        env={"PATH": os.environ["PATH"]},
    )
    async with (
        asyncio.timeout(90),
        Client(stdio_client(server), message_handler=handle, mode="legacy") as client,
    ):
        assert client.server_capabilities.tools is not None
        assert client.server_capabilities.tools.list_changed
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert "good.ok" in names
        assert "slow.ok" not in names
        assert not told.is_set()
        frozen.unlink()
        await told.wait()
        assert "slow.ok" in {tool.name for tool in (await client.list_tools()).tools}
