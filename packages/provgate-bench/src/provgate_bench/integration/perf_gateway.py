"""The perf run's gateway: the production gateway in front of the no-op server, timed.

Responsibility: implement ``perf.harness.GatewayHarness`` and the perf
micro-benchmark hooks. The gateway runs the way the floor proxy does: for
``memory`` in this process, for ``stdio`` and ``http`` in a child process
whose upstream is the no-op server in that child. Stage times are measured
inside the gateway, per call, and written by the child as JSON lines that
``take_stages`` reads.

Stages, in microseconds per call:

- ``policy``: the pin gate and the policy stage, the kernel and Cedar included;
- ``label``: the labelling stage (labelers, joins, upstream hints);
- ``codec``: reading and writing labels in ``_meta`` (FIDES, Agent Framework);
- ``audit``: appending audit records (hashing and queueing; the write is async);
- the redaction stage is reported under ``encode``, the last change to a result
  before the relay encodes it.

``decode`` is not separated: MCP message decoding happens in the SDK in the
gateway and in the floor proxy alike, so it is part of the floor. Time the
stages do not cover is the remainder of the added latency (ADR 0043). It must
not change any decision; the hooks only time.
"""

from __future__ import annotations

import contextlib
import json
import sys
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from typing import Final, TextIO

import anyio
import httpx2
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from mcp.server.stdio import stdio_server
from mcp_relay.interceptor import CallNext, Interceptor
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.transports import InMemoryUpstream
from mcp_relay.types import JsonObject, ToolCall, ToolDef, ToolResult
from provgate.codecs.agent_framework import AgentFrameworkCodec
from provgate.codecs.base import LabelCodec
from provgate.codecs.fides import FidesCodec
from provgate.config import HttpConfig, ServerConfig
from provgate.gateway.labelling import LabellingStage
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM
from provgate.policy.engine import PolicyEngineImpl
from provgate.ports import AuditSink, Decision, PolicyEngine, PolicyRequest
from provgate_agent.perf import measure_overhead

from provgate_bench.integration.gateway import (
    PRINCIPAL,
    REPO_ROOT,
    Built,
    GatewayHooks,
    InProcessGateway,
    no_observer,
)
from provgate_bench.perf.floor import STARTUP_TIMEOUT_S, free_port, wait_for_port
from provgate_bench.perf.harness import PerfHooks, Stage, ToolCaller, Transport
from provgate_bench.perf.servers import noop_server, payload

MODULE: Final = "provgate_bench.integration.perf_gateway"
SERVER: Final = ServerConfig.model_validate(
    {
        "id": "perf",
        "transport": {"kind": "stdio", "command": "noop"},
        "tools": {
            "noop": {
                "consequential": False,
                "result": {"integrity": "trusted_tool", "confidentiality": "public"},
            }
        },
    }
)
MODE: Final = "B"
MEGABYTE: Final = 1024 * 1024

_FRAME: ContextVar[_Frame | None] = ContextVar("perf_frame", default=None)


class _Frame:
    """Stage totals for one call. ``leaf`` is the time leaf timers have recorded so far."""

    __slots__ = ("leaf", "totals")

    def __init__(self) -> None:
        self.totals: dict[Stage, float] = defaultdict(float)
        self.leaf = 0.0


def _now() -> float:
    return time.perf_counter()


@contextlib.contextmanager
def _leaf(stage: Stage) -> Iterator[None]:
    frame = _FRAME.get()
    start = _now()
    try:
        yield
    finally:
        if frame is not None:
            spent = _now() - start
            frame.totals[stage] += spent
            frame.leaf += spent


class StageSink:
    """Where finished calls' stage totals go: a list here, a file in the child."""

    def __init__(self, out: TextIO | None = None) -> None:
        self._out = out
        self.calls: list[dict[Stage, float]] = []

    def record(self, totals: Mapping[Stage, float]) -> None:
        micros = {stage: seconds * 1e6 for stage, seconds in totals.items()}
        if self._out is None:
            self.calls.append(micros)
        else:
            self._out.write(json.dumps(micros) + "\n")
            self._out.flush()


class _FrameStage:
    """Outermost interceptor: opens a frame for the call and records it at the end."""

    def __init__(self, sink: StageSink) -> None:
        self._sink = sink

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        frame = _Frame()
        token = _FRAME.set(frame)
        try:
            return await call_next(call)
        finally:
            _FRAME.reset(token)
            self._sink.record(frame.totals)

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return list(tools)


class _TimedStage:
    """An interceptor's own time, without the stages after it or the leaf timers inside."""

    def __init__(self, inner: Interceptor, stage: Stage) -> None:
        self._inner = inner
        self._stage = stage

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        frame = _FRAME.get()
        if frame is None:
            return await self._inner.on_call(call, call_next)
        start, leaf_start = _now(), frame.leaf
        downstream = leaf_downstream = 0.0

        async def timed_next(forwarded: ToolCall) -> ToolResult:
            nonlocal downstream, leaf_downstream
            began, leaf_began = _now(), frame.leaf
            try:
                return await call_next(forwarded)
            finally:
                downstream += _now() - began
                leaf_downstream += frame.leaf - leaf_began

        try:
            return await self._inner.on_call(call, timed_next)
        finally:
            leaf_here = frame.leaf - leaf_start - leaf_downstream
            frame.totals[self._stage] += _now() - start - downstream - leaf_here

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return self._inner.on_list_tools(server_id, tools)


class _TimedAudit:
    def __init__(self, inner: AuditSink) -> None:
        self._inner = inner

    def append(self, kind: str, body: JsonObject) -> str:
        with _leaf("audit"):
            return self._inner.append(kind, body)


class _TimedCodec:
    name: str
    experimental: bool

    def __init__(self, inner: LabelCodec) -> None:
        self._inner = inner
        self.name = inner.name
        self.experimental = inner.experimental

    def decode(self, meta: JsonObject) -> LabelMap | None:
        with _leaf("codec"):
            return self._inner.decode(meta)

    def encode(self, labels: LabelMap) -> JsonObject:
        with _leaf("codec"):
            return self._inner.encode(labels)


class _TimedPolicy:
    """Policy time is in the policy stage already; this only keeps the interface."""

    def __init__(self, inner: PolicyEngine) -> None:
        self._inner = inner

    def decide(self, request: PolicyRequest) -> Decision:
        return self._inner.decide(request)

    def decide_approved(self, request: PolicyRequest) -> Decision:
        return self._inner.decide_approved(request)


STAGE_OF: Final[Mapping[str, Stage]] = {
    "PinGate": "policy",
    "PolicyStage": "policy",
    "LabellingStage": "label",
    "RedactionStage": "encode",
}


class TimingHooks(GatewayHooks):
    def __init__(self, sink: StageSink) -> None:
        self._sink = sink

    def policy(self, policy: PolicyEngine) -> PolicyEngine:
        return _TimedPolicy(policy)

    def audit(self, audit: AuditSink) -> AuditSink:
        return _TimedAudit(audit)

    def codecs(self) -> Sequence[LabelCodec]:
        return (_TimedCodec(FidesCodec()), _TimedCodec(AgentFrameworkCodec()))

    def interceptors(self, chain: list[Interceptor]) -> list[Interceptor]:
        timed: list[Interceptor] = [
            _TimedStage(stage, STAGE_OF[type(stage).__name__]) for stage in chain
        ]
        return [_FrameStage(self._sink), *timed]


# ---- serving --------------------------------------------------------------------------


@asynccontextmanager
async def _memory_session(sink: StageSink) -> AsyncIterator[ToolCaller]:
    gateway = InProcessGateway(hooks=TimingHooks(sink))
    async with gateway.session(noop_server(), SERVER, MODE) as session:
        yield session.client


async def serve(transport: str, port: int, stages: Path) -> None:  # pragma: no cover - child
    with stages.open("a", encoding="utf-8") as out:
        hooks = TimingHooks(StageSink(out))
        gateway = InProcessGateway(hooks=hooks, http=HttpConfig(port=port or 1))
        async with gateway.relay(noop_server(), SERVER, MODE) as (relay, built):
            assert built is not None
            if transport == "stdio":
                async with relay.running(), stdio_server() as (read, write):
                    server = relay.lowlevel
                    await server.run(read, write, server.create_initialization_options())
                return
            import uvicorn  # noqa: PLC0415 - only the HTTP child needs it

            token_file = stages.with_suffix(".token")
            token_file.touch(mode=0o600)
            token_file.write_text(built.tokens.add("perf", "mcp"), encoding="utf-8")
            app = relay.http_app(
                routes=built.gateway.routes(), middleware=built.gateway.middleware()
            )
            config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
            await uvicorn.Server(config).serve()


class GatewayPerfHarness:
    """``GatewayHarness`` over the production gateway with timing hooks."""

    def __init__(self, scratch: Path) -> None:
        self._sink = StageSink()
        self._stages_file = scratch / "stages.jsonl"
        self._stages_file.touch()
        self._offset = 0

    @asynccontextmanager
    async def _connect(self, transport: Transport) -> AsyncIterator[ToolCaller]:
        if transport == "memory":
            async with _memory_session(self._sink) as caller:
                yield caller
        elif transport == "stdio":
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", MODULE, "stdio", "0", str(self._stages_file)],
            )
            async with Client(params) as client:
                yield client
        else:
            async with self._http() as client:
                yield client

    def connect(self, transport: Transport) -> contextlib.AbstractAsyncContextManager[ToolCaller]:
        return self._connect(transport)

    @asynccontextmanager
    async def _http(self) -> AsyncIterator[ToolCaller]:
        port = free_port()
        process = await anyio.open_process(
            [sys.executable, "-m", MODULE, "http", str(port), str(self._stages_file)]
        )
        try:
            with anyio.fail_after(STARTUP_TIMEOUT_S):
                await anyio.to_thread.run_sync(wait_for_port, port)
            token = self._stages_file.with_suffix(".token").read_text(encoding="utf-8")
            headers = {"Authorization": f"Bearer {token}"}
            async with (
                httpx2.AsyncClient(headers=headers) as http,
                Client(
                    streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http)
                ) as client,
            ):
                yield client
        finally:
            process.terminate()
            await process.wait()

    def take_stages(self) -> Mapping[Stage, Sequence[float]]:
        calls = list(self._sink.calls)
        self._sink.calls.clear()
        with self._stages_file.open(encoding="utf-8") as stream:
            stream.seek(self._offset)
            calls += [json.loads(line) for line in stream if line.strip()]
            self._offset = stream.tell()
        merged: dict[Stage, list[float]] = defaultdict(list)
        for call in calls:
            for stage, micros in call.items():
                merged[stage].append(micros)
        return merged


def _bench_gateway(state: Path) -> Built:
    gateway = InProcessGateway()
    registry = UpstreamRegistry([InMemoryUpstream(SERVER.id, noop_server())])
    state.mkdir(parents=True, exist_ok=True)
    return gateway.build(SERVER, MODE, state, registry, no_observer)


def label_1mb(state: Path) -> Callable[[], object]:
    """Labels one 1 MB result with the gateway's labelling stage (labelers and codecs)."""
    built = _bench_gateway(state)
    stage = next(i for i in built.interceptors if isinstance(i, LabellingStage))
    call = ToolCall(
        server_id=SERVER.id, tool="noop", arguments={}, context_id="perf", request_id="1", meta={}
    )
    raw = ToolResult(content=[{"type": "text", "text": payload(MEGABYTE)}])
    return partial(stage.label, call, raw)


def policy_cache_hit(state: Path) -> Callable[[], object]:
    """One decision for a request the engine has decided before (a cache hit)."""
    built = _bench_gateway(state)
    config = InProcessGateway().config(SERVER, MODE, state)
    engine = PolicyEngineImpl.from_config(config, REPO_ROOT)
    del built
    request = PolicyRequest(
        server_id=SERVER.id,
        tool="noop",
        spec=SERVER.tools["noop"],
        arg_labels=(),
        control_label=BOTTOM,
        recipients=(),
        principal=PRINCIPAL,
    )
    engine.decide(request)
    return partial(engine.decide, request)


async def mode_a_overhead() -> Sequence[float]:
    """The runtime's own work per plan (load, check, interpret), median microseconds."""
    report = await anyio.to_thread.run_sync(measure_overhead)
    return [report.median_ns / 1000]


def perf_hooks(scratch: Path) -> PerfHooks:
    return PerfHooks(
        harness=GatewayPerfHarness(scratch),
        label_1mb=label_1mb(scratch / "label"),
        policy_cache_hit=policy_cache_hit(scratch / "policy"),
        mode_a_overhead=mode_a_overhead,
    )


if __name__ == "__main__":  # pragma: no cover - child entry point
    anyio.run(serve, sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]))
