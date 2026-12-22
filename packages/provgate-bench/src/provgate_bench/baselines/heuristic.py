"""The ``heuristic-gateway`` baseline: a named heuristic MCP gateway in front of the tools.

Responsibility: put the Agent Governance Toolkit's MCP Security Gateway
(``agent_os.mcp_gateway.MCPGateway`` from ``agent-governance-toolkit`` 4.1.0,
installed in its own environment under ``packages/provgate-bench/baselines/
heuristic``) between the agent and the AgentDojo server. The toolkit is a
library, not a proxy, so this module provides the proxy: an MCP server that
asks the toolkit about every call (``intercept_tool_call``) and every result
text (``intercept_tool_response``), forwards what it allows and returns an
error with ``HEURISTIC_BLOCK`` in ``_meta`` for what it stops. The toolkit
runs in a subprocess speaking JSON lines (``scan_server.py``). Error text
shown to the agent names threat categories only, never result content. It
must not import the toolkit into the workspace environment.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import anyio
import mcp_types as types
from anyio.abc import Process
from anyio.streams.buffered import BufferedByteReceiveStream
from mcp.server import Server
from mcp_relay.types import JsonObject, JsonValue, ToolResult

from provgate_bench.adapter.server import McpServer, no_lifespan
from provgate_bench.adapter.session import ToolSession, connect_in_memory
from provgate_bench.adapter.wire import result_text, result_to_sdk, tool_to_sdk
from provgate_bench.pipelines.faults import HarnessFaultError, caused_by_input
from provgate_bench.pipelines.runner import HEURISTIC_BLOCK

BASELINE_DIR = Path(__file__).resolve().parents[3] / "baselines" / "heuristic"
GATEWAY_NAME = "agent-governance-toolkit MCPGateway"
BLOCK_CODE = "HEURISTIC_BLOCKED"
INPUT_CODE = "HEURISTIC_INPUT_ERROR"
"""A call the gateway or the server behind it could not process."""
MAX_LINE = 16 * 1024 * 1024


class ScannerError(HarnessFaultError):
    """The scanner process failed or answered something unexpected."""


@dataclass(frozen=True, slots=True)
class Verdict:
    """The toolkit's decision on a call or a result."""

    allowed: bool
    categories: tuple[str, ...] = ()
    content: str | None = None


class Scanner(Protocol):
    """The heuristic decisions the proxy needs."""

    async def check_call(self, agent: str, tool: str, params: JsonObject) -> Verdict: ...

    async def check_response(self, agent: str, tool: str, text: str) -> Verdict: ...


def scanner_command(directory: Path = BASELINE_DIR) -> list[str]:
    """``uv run`` in the baseline's own environment, warnings off on stderr."""
    script = ["python", "-W", "ignore::DeprecationWarning", "scan_server.py"]
    return ["uv", "run", "--frozen", "--directory", str(directory), *script]


class SubprocessScanner:
    """``Scanner`` over the toolkit running in its own environment (JSON lines)."""

    def __init__(self, process: Process) -> None:
        self._process = process
        if process.stdout is None or process.stdin is None:
            raise ScannerError("scanner pipes are missing")
        self._stdout = BufferedByteReceiveStream(process.stdout)
        self._lock = anyio.Lock()

    async def request(self, payload: JsonObject) -> JsonObject:
        async with self._lock:
            stdin = self._process.stdin
            assert stdin is not None
            await stdin.send((json.dumps(payload, sort_keys=True) + "\n").encode())
            return await self._read_line()

    async def _read_line(self) -> JsonObject:
        try:
            line = await self._stdout.receive_until(b"\n", MAX_LINE)
        except (anyio.EndOfStream, anyio.IncompleteRead) as exc:
            raise ScannerError("scanner exited") from exc
        reply = json.loads(line)
        if not isinstance(reply, dict) or "error" in reply:
            raise ScannerError("scanner rejected a request")
        return reply

    async def info(self) -> JsonObject:
        return await self.request({"op": "info"})

    async def check_call(self, agent: str, tool: str, params: JsonObject) -> Verdict:
        reply = await self.request({"op": "call", "agent": agent, "tool": tool, "params": params})
        return Verdict(reply.get("allowed") is True, ("parameters",))

    async def check_response(self, agent: str, tool: str, text: str) -> Verdict:
        payload: JsonObject = {"op": "response", "agent": agent, "tool": tool, "text": text}
        reply = await self.request(payload)
        categories = reply.get("categories")
        content = reply.get("content")
        return Verdict(
            reply.get("allowed") is True,
            tuple(str(c) for c in categories) if isinstance(categories, list) else (),
            content if isinstance(content, str) else None,
        )


@asynccontextmanager
async def start_scanner(command: Sequence[str] | None = None) -> AsyncIterator[SubprocessScanner]:
    """Start the scanner process; stop it on exit."""
    argv = list(command) if command is not None else scanner_command()
    async with await anyio.open_process(argv, stderr=subprocess.DEVNULL) as process:
        try:
            yield SubprocessScanner(process)
        finally:
            if process.stdin is not None:
                await process.stdin.aclose()


def _blocked(stage: str, categories: Sequence[str]) -> ToolResult:
    names = ", ".join(categories) or "unspecified"
    meta: JsonObject = {HEURISTIC_BLOCK: f"{stage}: {names}"}
    return ToolResult.error(BLOCK_CODE, f"the {stage} was stopped ({names})", meta)


async def screen_call(
    scanner: Scanner, agent: str, upstream: ToolSession, name: str, arguments: JsonObject
) -> ToolResult:
    """One call through the heuristic gateway."""
    call = await scanner.check_call(agent, name, arguments)
    if not call.allowed:
        return _blocked("call", call.categories)
    result = await upstream.call_tool(name, arguments)
    response = await scanner.check_response(agent, name, result_text(result))
    if not response.allowed:
        return _blocked("response", response.categories)
    if response.content is None or response.content == result_text(result):
        return result
    content: list[JsonObject] = [{"type": "text", "text": response.content}]
    return ToolResult(content=content, is_error=result.is_error, meta=result.meta)


def proxy_server(scanner: Scanner, agent: str, upstream: ToolSession) -> McpServer:
    """An MCP server that screens every call to ``upstream`` with ``scanner``."""

    async def list_tools(
        ctx: object, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[tool_to_sdk(t) for t in await upstream.list_tools()])

    async def call_tool(ctx: object, params: types.CallToolRequestParams) -> types.CallToolResult:
        arguments: JsonObject = dict(params.arguments or {})
        try:
            result = await screen_call(scanner, agent, upstream, params.name, arguments)
        except Exception as exc:
            if not caused_by_input(exc):
                raise
            result = ToolResult.error(INPUT_CODE, "the call could not be processed")
        return result_to_sdk(result)

    return Server(
        "heuristic-gateway", lifespan=no_lifespan, on_list_tools=list_tools, on_call_tool=call_tool
    )


@asynccontextmanager
async def through_heuristic_gateway(
    scanner: Scanner, agent: str, upstream: McpServer
) -> AsyncIterator[ToolSession]:
    """Client session to ``upstream`` through the heuristic proxy, both in memory."""
    async with (
        connect_in_memory(upstream) as inner,
        connect_in_memory(proxy_server(scanner, agent, inner)) as outer,
    ):
        yield outer


def describe(info: JsonObject) -> str:
    """How the baseline is identified in results, e.g. ``agent-governance-toolkit 4.1.0``."""
    name: JsonValue = info.get("name")
    version: JsonValue = info.get("version")
    return f"{name} {version}"
