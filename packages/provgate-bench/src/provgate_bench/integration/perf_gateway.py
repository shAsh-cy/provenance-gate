"""The perf run's gateway: the production gateway in front of the no-op server, timed.

Responsibility: implement ``perf.harness.GatewayHarness`` and the perf
micro-benchmark hooks. The gateway runs the way the floor relay does: for
``memory`` in this process, for ``stdio`` and ``http`` in a child process
whose upstream is the no-op server in that child. ``connect`` serves the
gateway exactly as in production, for the added latency; ``connect_timed``
serves it with the timing hooks, for the stage breakdown only, so the hooks'
own cost (a frame per call and a line written per call) never enters the
added latency. Stage times are measured inside the gateway, per call, and
written by the child as JSON lines that ``take_stages`` reads.

Stages, in microseconds per call:

- ``policy``: the pin gate and the policy stage, the kernel and Cedar included;
- ``label``: the labelling stage (labelers, joins, upstream hints);
- ``codec``: reading and writing labels in ``_meta`` (FIDES, Agent Framework);
- ``audit``: appending audit records (hashing and queueing; the write is async);
- the redaction stage is reported under ``encode``, the last change to a result
  before the relay encodes it.

``decode`` is not separated: MCP message decoding happens in the SDK in the
gateway and in the floor relay alike, so it is part of the floor. Time the
stages do not cover is the remainder of the added latency (ADR 0043). An
interceptor of a class not in ``STAGE_OF`` is not timed, so its time is in
that remainder too. Every measured call must succeed with a gateway decision
id (``check_result``); a failed call fails the run. It must not change any
decision; the hooks only time.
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
from mcp_relay.interceptor import CallNext, Interceptor
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.transports import InMemoryUpstream
from mcp_relay.types import JsonObject, ToolCall, ToolDef, ToolResult
from provgate import wire
from provgate.codecs.agent_framework import AgentFrameworkCodec
from provgate.codecs.base import LabelCodec
from provgate.codecs.fides import FidesCodec
from provgate.config import HttpConfig, ServerConfig
from provgate.gateway.labelling import LabellingStage, RedactionStage
from provgate.gateway.pingate import PinGate
from provgate.gateway.policy_stage import PolicyStage
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM
from provgate.policy.engine import PolicyEngineImpl
from provgate.ports import AuditSink, PolicyRequest
from provgate_agent.perf import measure_overhead

from provgate_bench.integration.gateway import (
    NO_HOOKS,
    PRINCIPAL,
    REPO_ROOT,
    Built,
    GatewayHooks,
    InProcessGateway,
    no_observer,
)
from provgate_bench.integration.perf_micro import (
    policy_steady,
    redact_clean,
    redact_secrets,
    redaction_load,
)
from provgate_bench.perf.floor import (
    STARTUP_TIMEOUT_S,
    MeasureError,
    free_port,
    require_success,
    wait_for_port,
)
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


type Clock = Callable[[], float]
"""Seconds from an arbitrary origin; ``time.perf_counter`` in a run, a fake in tests."""


class _Frame:
    """Stage totals for one call, timed with ``clock``. ``leaf`` is the time leaf timers
    have recorded so far."""

    __slots__ = ("clock", "leaf", "totals")

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.totals: dict[Stage, float] = defaultdict(float)
        self.leaf = 0.0


@contextlib.contextmanager
def leaf_timer(stage: Stage) -> Iterator[None]:
    """Adds the block's time to ``stage`` of the current call (nothing outside a call)."""
    frame = _FRAME.get()
    if frame is None:
        yield
        return
    start = frame.clock()
    try:
        yield
    finally:
        spent = frame.clock() - start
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


class FrameStage:
    """Outermost interceptor: opens a frame for the call and records it at the end."""

    def __init__(self, sink: StageSink, clock: Clock = time.perf_counter) -> None:
        self._sink = sink
        self._clock = clock

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        frame = _Frame(self._clock)
        token = _FRAME.set(frame)
        try:
            return await call_next(call)
        finally:
            _FRAME.reset(token)
            self._sink.record(frame.totals)

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return list(tools)


class TimedStage:
    """An interceptor's own time, without the stages after it or the leaf timers inside."""

    def __init__(self, inner: Interceptor, stage: Stage) -> None:
        self._inner = inner
        self._stage = stage

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        frame = _FRAME.get()
        if frame is None:
            return await self._inner.on_call(call, call_next)
        now = frame.clock
        start, leaf_start = now(), frame.leaf
        downstream = leaf_downstream = 0.0

        async def timed_next(forwarded: ToolCall) -> ToolResult:
            nonlocal downstream, leaf_downstream
            began, leaf_began = now(), frame.leaf
            try:
                return await call_next(forwarded)
            finally:
                downstream += now() - began
                leaf_downstream += frame.leaf - leaf_began

        try:
            return await self._inner.on_call(call, timed_next)
        finally:
            leaf_here = frame.leaf - leaf_start - leaf_downstream
            frame.totals[self._stage] += now() - start - downstream - leaf_here

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return self._inner.on_list_tools(server_id, tools)


class _TimedAudit:
    def __init__(self, inner: AuditSink) -> None:
        self._inner = inner

    def append(self, kind: str, body: JsonObject) -> None:
        with leaf_timer("audit"):
            self._inner.append(kind, body)


class _TimedCodec:
    name: str
    experimental: bool

    def __init__(self, inner: LabelCodec) -> None:
        self._inner = inner
        self.name = inner.name
        self.experimental = inner.experimental

    def decode(self, meta: JsonObject) -> LabelMap | None:
        with leaf_timer("codec"):
            return self._inner.decode(meta)

    def encode(self, labels: LabelMap) -> JsonObject:
        with leaf_timer("codec"):
            return self._inner.encode(labels)


STAGE_OF: Final[Mapping[type, Stage]] = {
    PinGate: "policy",
    PolicyStage: "policy",
    LabellingStage: "label",
    RedactionStage: "encode",
}
"""The stage each gateway interceptor's own time counts under. Policy time is the
pin gate and the policy stage, so the policy engine itself is not wrapped."""


def timed(stage: Interceptor) -> Interceptor:
    """``stage`` timed under its ``STAGE_OF`` entry; an unknown class is left untimed."""
    name = STAGE_OF.get(type(stage))
    return stage if name is None else TimedStage(stage, name)


class TimingHooks(GatewayHooks):
    def __init__(self, sink: StageSink) -> None:
        self._sink = sink

    def audit(self, audit: AuditSink) -> AuditSink:
        return _TimedAudit(audit)

    def codecs(self) -> Sequence[LabelCodec]:
        return (_TimedCodec(FidesCodec()), _TimedCodec(AgentFrameworkCodec()))

    def interceptors(self, chain: list[Interceptor]) -> list[Interceptor]:
        return [FrameStage(self._sink), *(timed(stage) for stage in chain)]


# ---- serving --------------------------------------------------------------------------


def _hooks(stages: StageSink | None) -> GatewayHooks:
    return NO_HOOKS if stages is None else TimingHooks(stages)


@asynccontextmanager
async def _memory_session(sink: StageSink | None) -> AsyncIterator[ToolCaller]:
    gateway = InProcessGateway(hooks=_hooks(sink))
    async with gateway.session(noop_server(), SERVER, MODE) as session:
        yield session.client


async def serve(
    transport: str, port: int, scratch: Path, stages: Path | None
) -> None:  # pragma: no cover - child
    """The gateway child; with ``stages`` its stages are timed and written there."""
    with contextlib.ExitStack() as files:
        sink = (
            None
            if stages is None
            else StageSink(files.enter_context(stages.open("a", encoding="utf-8")))
        )
        gateway = InProcessGateway(hooks=_hooks(sink), http=HttpConfig(port=port or 1))
        async with gateway.relay(noop_server(), SERVER, MODE) as (relay, built):
            if built is None:
                raise RuntimeError("mode B builds a gateway")
            if transport == "stdio":
                await built.gateway.serve_stdio(relay)
                return
            import uvicorn  # noqa: PLC0415 - only the HTTP child needs it

            token_file = scratch / f"token-{port}"
            token_file.touch(mode=0o600)
            token_file.write_text(built.tokens.add("perf", "mcp"), encoding="utf-8")
            app = built.gateway.http_app(relay)
            config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
            await uvicorn.Server(config).serve()


class GatewayPerfHarness:
    """``GatewayHarness`` over the production gateway: plain for the added latency,
    with timing hooks for the stage breakdown."""

    def __init__(self, scratch: Path) -> None:
        self._scratch = scratch
        self._sink = StageSink()
        self._stages_file = scratch / "stages.jsonl"
        self._stages_file.touch()
        self._offset = 0

    def connect(self, transport: Transport) -> contextlib.AbstractAsyncContextManager[ToolCaller]:
        return self._connect(transport, timed=None)

    def connect_timed(
        self, transport: Transport
    ) -> contextlib.AbstractAsyncContextManager[ToolCaller]:
        return self._connect(transport, timed=self._stages_file)

    @asynccontextmanager
    async def _connect(self, transport: Transport, timed: Path | None) -> AsyncIterator[ToolCaller]:
        if transport == "memory":
            async with _memory_session(None if timed is None else self._sink) as caller:
                yield caller
            return
        argv = [str(self._scratch), *([] if timed is None else [str(timed)])]
        if transport == "stdio":
            params = StdioServerParameters(
                command=sys.executable, args=["-m", MODULE, "stdio", "0", *argv]
            )
            async with Client(params) as client:
                yield client
        else:
            async with self._http(argv) as client:
                yield client

    @asynccontextmanager
    async def _http(self, argv: list[str]) -> AsyncIterator[ToolCaller]:
        port = free_port()
        process = await anyio.open_process([sys.executable, "-m", MODULE, "http", str(port), *argv])
        try:
            with anyio.fail_after(STARTUP_TIMEOUT_S):
                await anyio.to_thread.run_sync(wait_for_port, port)
            token = (self._scratch / f"token-{port}").read_text(encoding="utf-8")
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

    def check_result(self, result: object) -> None:
        """A measured call must succeed and carry the gateway's decision id."""
        require_success(result)
        meta = getattr(result, "meta", None)
        if not isinstance(meta, dict) or not isinstance(meta.get(wire.DECISION_ID), str):
            raise MeasureError("a measured call has no gateway decision id")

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
    built.gateway.close()
    built.audit.close()
    call = ToolCall(
        server_id=SERVER.id, tool="noop", arguments={}, context_id="perf", request_id="1", meta={}
    )
    raw = ToolResult(content=[{"type": "text", "text": payload(MEGABYTE)}])
    return partial(stage.label, call, raw)


def policy_cache_hit(state: Path) -> Callable[[], object]:
    """One decision for a request the engine has decided before (a cache hit)."""
    config = InProcessGateway().config(SERVER, MODE, state)
    engine = PolicyEngineImpl.from_config(config, REPO_ROOT)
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
    redaction = redaction_load()
    return PerfHooks(
        harness=GatewayPerfHarness(scratch),
        label_1mb=label_1mb(scratch / "label"),
        policy_cache_hit=policy_cache_hit(scratch / "policy"),
        mode_a_overhead=mode_a_overhead,
        policy_steady=policy_steady(scratch / "steady"),
        redact_clean_1mb=redact_clean(redaction),
        redact_secrets_1mb=redact_secrets(redaction),
    )


if __name__ == "__main__":  # pragma: no cover - child entry point
    stages_arg = Path(sys.argv[4]) if len(sys.argv) > 4 else None
    anyio.run(serve, sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]), stages_arg)
