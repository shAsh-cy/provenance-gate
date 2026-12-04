"""Reaching a case's AgentDojo server over stdio.

Responsibility: the command line that starts ``provgate_bench.adapter.serve``
for one case, and a ``ToolSession`` over the MCP SDK's stdio client. The
sandbox launcher wraps this command at integration. It must not run agents.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from provgate_bench.adapter.cases import Case
from provgate_bench.adapter.session import McpToolSession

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
