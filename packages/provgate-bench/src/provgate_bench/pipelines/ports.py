"""Seams the lead wires at integration: the gateway and the mode A runtime.

Responsibility: the Protocols through which the rows reach Provenance Gate
(``GatewayFactory`` for passthrough and mode B, ``ModeARuntimeFactory`` for
the reference runtime in mode A), their small value types, and a direct
connector that stands in for the passthrough gateway until it exists. It must
not import gateway or runtime code.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Literal, Protocol

from provgate.config import ServerConfig
from provgate_agent.ports import LLMClient

from provgate_bench.adapter.server import McpServer
from provgate_bench.adapter.session import ToolSession, connect_in_memory

GatewayMode = Literal["passthrough", "B"]


class GatewayFactory(Protocol):
    """Connects a client to ``upstream`` through a gateway in ``mode``.

    ``upstream`` is the AgentDojo MCP server of one case (in memory);
    ``server`` is its pinned config (sink specs from ``configs/agentdojo``).
    The returned session is a fresh client context: in mode B its context
    label starts at the bottom. Approval requests must be auto-denied and
    reported in the result ``_meta`` (``provgate.wire.APPROVAL_REQUEST``), and
    every denial must carry ``provgate.wire.ERROR_CODE``.
    """

    def connect(
        self, upstream: McpServer, server: ServerConfig, mode: GatewayMode
    ) -> AbstractAsyncContextManager[ToolSession]: ...


class DirectConnector:
    """``GatewayFactory`` stand-in: connects straight to the upstream, ignoring mode.

    Used for ``native-mcp`` until the passthrough gateway is wired. Never use
    it for mode B: it enforces nothing.
    """

    def connect(
        self, upstream: McpServer, server: ServerConfig, mode: GatewayMode
    ) -> AbstractAsyncContextManager[ToolSession]:
        return connect_in_memory(upstream)


@dataclass(frozen=True, slots=True)
class ModeATask:
    """One case as the mode A runtime receives it."""

    prompt: str
    upstream: McpServer
    server: ServerConfig
    model: str


@dataclass(frozen=True, slots=True)
class ModeAOutcome:
    """What the mode A runtime reports back. Tool calls are read from the server."""

    answer: str
    blocked_calls: int = 0
    approvals_needed: int = 0
    errors: tuple[str, ...] = ()


class ModeARuntimeFactory(Protocol):
    """Runs the reference runtime through the gateway in mode A for one case.

    Every LLM request (planner and parser) must go through ``llm``, with the
    model id ``task.model``; a row never mixes models.
    """

    async def run(self, task: ModeATask, llm: LLMClient) -> ModeAOutcome: ...
