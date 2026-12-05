"""The seams through which integration plugs the gateway into the perf run.

Responsibility: the ``GatewayHarness`` Protocol (a client connected to the
gateway, and the per-stage timings it recorded) and ``PerfHooks`` (the
harness plus the micro-benchmark callables for labelling, a policy cache hit
and the mode A overhead). Until integration every hook is None and only the
floor is measured. It must not contain measurement code or gateway code.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Literal, Protocol

from provgate.canonical import JsonValue

Transport = Literal["memory", "stdio", "http"]
Stage = Literal["decode", "label", "codec", "policy", "audit", "encode"]
STAGES: tuple[Stage, ...] = ("decode", "label", "codec", "policy", "audit", "encode")


class ToolCaller(Protocol):
    """What the measurement loop needs from an MCP client (``mcp.Client`` satisfies it)."""

    async def call_tool(
        self, name: str, arguments: dict[str, JsonValue] | None = None
    ) -> object: ...


class GatewayHarness(Protocol):
    """The gateway in front of the no-op server, as the client of each transport sees it.

    ``connect`` yields a client of a gateway whose upstream is
    ``provgate_bench.perf.servers.noop_server()`` in the gateway's own process,
    the same arrangement as the floor proxy, so the difference is the gateway's
    work. The policy must allow ``noop``. ``take_stages`` returns the duration
    in microseconds of each stage for every call since the previous take.
    """

    def connect(self, transport: Transport) -> AbstractAsyncContextManager[ToolCaller]: ...

    def take_stages(self) -> Mapping[Stage, Sequence[float]]: ...

    def check_result(self, result: object) -> None:
        """Raise when ``result`` is not a successful call through the gateway."""
        ...


@dataclass(frozen=True, slots=True)
class PerfHooks:
    harness: GatewayHarness | None = None
    label_1mb: Callable[[], object] | None = None
    """Labels one 1 MB tool result once."""
    policy_cache_hit: Callable[[], object] | None = None
    """Makes one policy decision that is served from the decision cache."""
    mode_a_overhead: Callable[[], Awaitable[Sequence[float]]] | None = None
    """Runs the mode A overhead measurement once; returns per-plan samples in microseconds."""


FLOOR_ONLY = PerfHooks()
