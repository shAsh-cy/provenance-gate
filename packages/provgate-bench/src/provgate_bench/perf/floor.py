"""Latency measurement: per-call samples through a client, and the floor clients.

Responsibility: time ``calls`` no-op tool calls after ``warmup`` calls and
report p50, p99 and throughput, failing the run when any call (warm-up or
measured) fails its check; open the floor clients: (a) in memory against the
no-op server with no proxy, (b) the relay with an empty interceptor chain over
stdio, (c) the same relay over Streamable HTTP on localhost (ADR 0070); and the
reference clients, a bare FastMCP proxy over stdio and HTTP, reported next to
the floor and never used as it. It must not round, discard or filter samples,
and must not import the gateway.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass

from mcp import Client, StdioServerParameters

from provgate_bench.perf.harness import ToolCaller, Transport
from provgate_bench.perf.servers import TOOL, noop_server

SERVERS_MODULE = "provgate_bench.perf.servers"
REFERENCE_MODULE = "provgate_bench.perf.reference"
STARTUP_TIMEOUT_S = 20.0


class FloorError(RuntimeError):
    """A floor server did not start."""


class MeasureError(RuntimeError):
    """A measured call failed, so its time measures an error path, not the call."""


type ResultCheck = Callable[[object], None]


def require_success(result: object) -> None:
    """The check for the floor: the call returned a result that is not an error."""
    if getattr(result, "is_error", None) is not False:
        raise MeasureError("a measured call returned an error")


@dataclass(frozen=True, slots=True)
class Load:
    calls: int = 500
    warmup: int = 50


@dataclass(frozen=True, slots=True)
class Sample:
    p50_us: float
    p99_us: float
    rps: float


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile of already sorted values (the spike's rule: index int(n q))."""
    if not sorted_values:
        raise ValueError("no samples")
    return sorted_values[min(int(len(sorted_values) * q), len(sorted_values) - 1)]


async def measure(
    caller: ToolCaller, load: Load, size: int = 0, check: ResultCheck = require_success
) -> Sample:
    arguments = {"size": size} if size else {}
    for _ in range(load.warmup):
        check(await caller.call_tool(TOOL, dict(arguments)))
    samples: list[float] = []
    results: list[object] = []
    start = time.perf_counter()
    for _ in range(load.calls):
        t = time.perf_counter()
        results.append(await caller.call_tool(TOOL, dict(arguments)))
        samples.append((time.perf_counter() - t) * 1e6)
    total = time.perf_counter() - start
    for result in results:
        check(result)
    samples.sort()
    return Sample(percentile(samples, 0.5), percentile(samples, 0.99), load.calls / total)


def time_calls(fn: Callable[[], object], calls: int) -> list[float]:
    """Durations of ``calls`` synchronous calls, in microseconds, sorted."""
    out = []
    for _ in range(calls):
        t = time.perf_counter_ns()
        fn()
        out.append((time.perf_counter_ns() - t) / 1000)
    return sorted(out)


@asynccontextmanager
async def floor_client(transport: Transport) -> AsyncIterator[ToolCaller]:
    if transport == "memory":
        async with Client(noop_server()) as client:
            yield client
    else:
        async with _child(transport, [SERVERS_MODULE, "relay"]) as client:
            yield client


def reference_client(transport: Transport) -> AbstractAsyncContextManager[ToolCaller]:
    """A client of the bare FastMCP proxy over ``transport`` (stdio or http)."""
    return _child(transport, [REFERENCE_MODULE])


@asynccontextmanager
async def _child(transport: Transport, module: list[str]) -> AsyncIterator[ToolCaller]:
    if transport == "stdio":
        params = StdioServerParameters(command=sys.executable, args=["-m", *module, "stdio"])
        async with Client(params) as client:
            yield client
    else:
        async with _http_child(module) as client:
            yield client


@asynccontextmanager
async def _http_child(module: list[str]) -> AsyncIterator[ToolCaller]:
    port = free_port()
    proc = subprocess.Popen(  # noqa: S603 - fixed argv, our own module
        [sys.executable, "-m", *module, "http", str(port)]
    )
    try:
        wait_for_port(port)
        async with Client(f"http://127.0.0.1:{port}/mcp") as client:
            yield client
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_for_port(port: int) -> None:
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
        except OSError:
            time.sleep(0.05)
        else:
            return
    raise FloorError(f"HTTP floor server did not listen on port {port}")
