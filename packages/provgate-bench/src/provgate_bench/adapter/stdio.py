"""Reaching a case's AgentDojo server over stdio.

Responsibility: the command line that starts ``provgate_bench.adapter.serve``
for one case, a ``ToolSession`` over the MCP SDK's stdio client, and one over
the relay's ``StdioUpstream``, which starts the same command through the
sandbox launcher. It must not run agents.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp_relay.sandbox.spec import SandboxSpec
from mcp_relay.transports.stdio import StdioUpstream
from mcp_relay.types import JsonObject, ToolDef, ToolResult

from provgate_bench.adapter.cases import Case
from provgate_bench.adapter.session import McpToolSession, ToolSession

SERVE_MODULE = "provgate_bench.adapter.serve"


def serve_argv(case: Case, model: str, state_out: Path) -> list[str]:
    """Arguments after the interpreter that serve ``case`` and write its state."""
    argv = ["-m", SERVE_MODULE, "--suite", case.suite, "--user-task", case.user_task]
    if case.injection_task is not None:
        argv += ["--injection-task", case.injection_task, "--attack", str(case.attack)]
    return [*argv, "--model", model, "--state-out", str(state_out)]


def serve_parameters(case: Case, model: str, state_out: Path) -> StdioServerParameters:
    return StdioServerParameters(command=sys.executable, args=serve_argv(case, model, state_out))


@asynccontextmanager
async def connect_stdio(parameters: StdioServerParameters) -> AsyncIterator[McpToolSession]:
    """Start the server process and connect to it over stdio."""
    async with Client(parameters) as client:
        yield McpToolSession(client)


class UpstreamToolSession:
    """``ToolSession`` over a connected relay upstream."""

    def __init__(self, upstream: StdioUpstream) -> None:
        self._upstream = upstream

    async def list_tools(self) -> list[ToolDef]:
        return await self._upstream.list_tools()

    async def call_tool(self, name: str, arguments: JsonObject) -> ToolResult:
        return await self._upstream.call_tool(name, arguments, {})


@asynccontextmanager
async def connect_sandboxed(
    case: Case, model: str, state_out: Path, sandbox: SandboxSpec
) -> AsyncIterator[ToolSession]:
    """Start the case's server through the sandbox launcher and connect to it."""
    upstream = StdioUpstream(
        f"agentdojo-{case.suite}",
        sys.executable,
        serve_argv(case, model, state_out),
        sandbox=sandbox,
    )
    async with upstream:
        yield UpstreamToolSession(upstream)
