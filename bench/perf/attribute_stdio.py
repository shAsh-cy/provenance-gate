"""Attribute the gateway's added latency on stdio to named causes.

Run as ``uv run python bench/perf/attribute_stdio.py [--rounds 3] [--calls 2000]
[--size 1024]``. Prints one JSON object per measurement and a final table.

What it measures, all for the perf no-op tool with a ``size``-byte result:

1. End to end over stdio, interleaved in rounds: the relay with an empty
   interceptor chain (the ADR 0070 floor) and the production gateway (mode B,
   no timing hooks), each in its own child process. Per variant: wall p50 and
   p99 at the client, child CPU per call and its system part (``/proc/<pid>/stat``, all threads)
   and client CPU per call. The CPU columns are less sensitive to machine load
   than the wall columns.
2. In process, main-thread CPU per call (``time.thread_time``), as the minimum
   over repeats of the mean of a batch, which is the figure least inflated by
   other load:
   - the interceptor chain with a stub terminal, one stage added at a time
     (pin gate, policy stage, labelling stage, redaction stage), so each
     stage's cost is the difference between two prefixes;
   - inside the policy stage: control labels, the call hash, the decision id,
     building the policy request, the engine decision (a cache hit), the
     decision record (audit queue and event bus), and the result ``_meta``;
   - the context resolver;
   - the SDK work that grows with the gateway's bigger result ``_meta``:
     validating the result into the SDK model, serialising the JSON-RPC
     response line, and on the client parsing the line and validating the
     result;
   - the audit writer thread's CPU per call (process CPU minus main-thread
     CPU), which competes with the main thread for the GIL.
3. In process over the memory transport, event-loop callbacks per call are
   counted for both variants, to check whether the gateway adds task switches.

It changes nothing in the gateway; it builds it, calls it and times it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path

import anyio
import mcp_types
from mcp import Client, StdioServerParameters
from mcp_relay import wire
from mcp_relay.interceptor import build_chain
from mcp_relay.server import ProcessContextResolver
from mcp_relay.types import ToolCall, ToolResult
from provgate.gateway.policy_stage import upstream_meta
from provgate.gateway.wiring import GatewayContexts, call_hasher
from provgate_bench.integration.gateway import InProcessGateway
from provgate_bench.integration.perf_gateway import MODE, SERVER, StageSink, TimingHooks
from provgate_bench.perf.servers import TOOL, empty_relay, noop_server, proxy_server

CLK = os.sysconf("SC_CLK_TCK")
BATCH = 200
REPEATS = 15


def load1() -> float:
    return round(os.getloadavg()[0], 2)


# ---- end to end over stdio ---------------------------------------------------------


def _children() -> set[int]:
    out: set[int] = set()
    for task in os.listdir("/proc/self/task"):
        with open(f"/proc/self/task/{task}/children", encoding="ascii") as f:
            out |= {int(x) for x in f.read().split()}
    return out


def _cpu_seconds(pid: int) -> tuple[float, float]:
    """User and system CPU seconds of ``pid``, all threads."""
    with open(f"/proc/{pid}/stat", encoding="ascii") as f:
        fields = f.read().rsplit(")", 1)[1].split()
    return int(fields[11]) / CLK, int(fields[12]) / CLK


VARIANTS = {
    "floor": ["-m", "provgate_bench.perf.servers", "relay", "stdio"],
    "gateway": ["-m", "provgate_bench.integration.perf_gateway", "stdio", "0"],
}


async def end_to_end(variant: str, calls: int, size: int, scratch: Path) -> dict[str, object]:
    args = [*VARIANTS[variant], *([str(scratch)] if variant == "gateway" else [])]
    before = _children()
    async with Client(StdioServerParameters(command=sys.executable, args=args)) as client:
        (pid,) = _children() - before
        arguments = {"size": size}
        for _ in range(200):
            await client.call_tool(TOOL, dict(arguments))
        child0, own0 = _cpu_seconds(pid), time.process_time()
        samples = []
        for _ in range(calls):
            start = time.perf_counter()
            result = await client.call_tool(TOOL, dict(arguments))
            samples.append((time.perf_counter() - start) * 1e6)
        child1, own1 = _cpu_seconds(pid), time.process_time()
        if result.is_error:
            raise RuntimeError("a measured call failed")
    samples.sort()
    return {
        "variant": variant,
        "n": calls,
        "p50_us": round(samples[calls // 2], 1),
        "p99_us": round(samples[int(calls * 0.99)], 1),
        "child_cpu_us": round((sum(child1) - sum(child0)) / calls * 1e6, 1),
        "child_sys_us": round((child1[1] - child0[1]) / calls * 1e6, 1),
        "client_cpu_us": round((own1 - own0) / calls * 1e6, 1),
        "load1": load1(),
    }


# ---- in process --------------------------------------------------------------------


async def cpu_per_call(step: Callable[[], Awaitable[object]]) -> tuple[float, float]:
    """Minimum and median over repeats of main-thread CPU per call, in microseconds."""
    per_call = []
    for _ in range(REPEATS):
        start = time.thread_time()
        for _ in range(BATCH):
            await step()
        per_call.append((time.thread_time() - start) / BATCH * 1e6)
    return round(min(per_call), 1), round(statistics.median(per_call), 1)


async def interleaved(
    steps: dict[str, Callable[[], Awaitable[object]]],
) -> dict[str, tuple[float, float]]:
    """``cpu_per_call`` for several steps with their repeats interleaved, so drift in
    machine load affects every step alike; differences between steps are then fair."""
    per_call: dict[str, list[float]] = {name: [] for name in steps}
    for _ in range(REPEATS):
        for name, step in steps.items():
            start = time.thread_time()
            for _ in range(BATCH):
                await step()
            per_call[name].append((time.thread_time() - start) / BATCH * 1e6)
    return {n: (round(min(v), 1), round(statistics.median(v), 1)) for n, v in per_call.items()}


def sync_step(fn: Callable[[], object]) -> Callable[[], Awaitable[object]]:
    async def step() -> object:
        return fn()

    return step


async def relay_over_proxy(size: int) -> dict[str, tuple[float, float]]:
    """The relay's own conversions: the empty-chain relay against a bare SDK proxy,
    whole calls over the memory transport, main-thread CPU per call."""
    relay = empty_relay()
    arguments = {"size": size}
    async with (
        relay.running(),
        Client(relay.lowlevel) as through_relay,
        Client(noop_server()) as upstream,
        Client(proxy_server(upstream)) as through_proxy,
    ):
        return await interleaved(
            {
                "memory call through the bare SDK proxy (old floor)": lambda: (
                    through_proxy.call_tool(TOOL, dict(arguments))
                ),
                "memory call through the empty-chain relay (new floor)": lambda: (
                    through_relay.call_tool(TOOL, dict(arguments))
                ),
            }
        )


async def in_process(size: int, args_scratch: Path) -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    gateway = InProcessGateway()
    async with gateway.relay(noop_server(), SERVER, MODE) as (relay, built), relay.running():
        assert built is not None
        await relay.list_tools()
        context = built.gateway.stdio_context_id
        call = ToolCall(SERVER.id, TOOL, {"size": size}, context, "r1", {})
        raw = await relay._registry.get(SERVER.id).call_tool(TOOL, {"size": size}, {})

        async def terminal(forwarded: ToolCall, /) -> ToolResult:
            return raw

        stages = built.interceptors
        names = ["empty chain", "+ pin gate", "+ policy stage", "+ labelling", "+ redaction"]
        chains = {f"chain {n}": build_chain(stages[:k], terminal) for k, n in enumerate(names)}
        with (args_scratch / "stages.jsonl").open("a", encoding="utf-8") as sink_file:
            timed = TimingHooks(StageSink(sink_file)).interceptors(list(stages))
            chains["chain, all stages with the perf timing hooks"] = build_chain(timed, terminal)
            steps = {n: (lambda c=c: c(call)) for n, c in chains.items()}
            out.update(await interleaved(steps))
        full = build_chain(stages, terminal)
        result = await full(call)
        out.update(await _policy_parts(stages[1], call, raw))
        resolver = GatewayContexts(built.gateway)
        out["context resolver (gateway)"] = await cpu_per_call(sync_step(lambda: resolver(None)))
        plain = ProcessContextResolver()
        out["context resolver (floor)"] = await cpu_per_call(sync_step(lambda: plain(None)))
        out.update(await _sdk_parts(raw, result))
        out["audit writer thread (CPU per call)"] = await _writer_cpu(full, call)
    return out


async def _policy_parts(
    stage: object, call: ToolCall, raw: ToolResult
) -> dict[str, tuple[float, float]]:
    control = stage._control  # type: ignore[attr-defined]
    labels = control.labels_for(call)
    request = stage._request(call, labels)  # type: ignore[attr-defined]
    policy = stage._policy  # type: ignore[attr-defined]
    ids = stage._ids  # type: ignore[attr-defined]
    decision = policy.decide(request)
    call_hash = call_hasher(
        replace(call, meta=upstream_meta(call.meta)), labels.args, labels.control
    )

    def record() -> None:
        stage._record(call, labels, decision, "d1", call_hash)  # type: ignore[attr-defined]

    def meta() -> ToolResult:
        replace(call, meta=upstream_meta(call.meta))
        return raw.with_meta({"a": "d1", "b": call.context_id}).with_meta({})

    parts = {
        "policy: control labels": lambda: control.labels_for(call),
        "policy: call hash": lambda: call_hasher(
            replace(call, meta=upstream_meta(call.meta)), labels.args, labels.control
        ),
        "policy: decision id": ids.new_id,
        "policy: build request": lambda: stage._request(call, labels),  # type: ignore[attr-defined]
        "policy: engine decide (cache hit)": lambda: policy.decide(request),
        "policy: decision record (audit queue, events)": record,
        "policy: forward and result _meta": meta,
    }
    return {name: await cpu_per_call(sync_step(fn)) for name, fn in parts.items()}


def _response_line(result: ToolResult) -> str:
    sdk = wire.sdk_result(result)
    message = mcp_types.JSONRPCResponse(
        jsonrpc="2.0", id=7, result=sdk.model_dump(by_alias=True, mode="json", exclude_none=True)
    )
    return message.model_dump_json(by_alias=True, exclude_unset=True)


async def _sdk_parts(raw: ToolResult, gated: ToolResult) -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    for name, result in (("floor", raw), ("gateway", gated)):
        line = _response_line(result)
        dumped = wire.sdk_result(result).model_dump(by_alias=True, mode="json", exclude_none=True)
        out[f"sdk: response bytes ({name})"] = (float(len(line)), float(len(line)))
        out[f"sdk: server result to model and line ({name})"] = await cpu_per_call(
            sync_step(lambda r=result: _response_line(r))
        )
        out[f"sdk: client parse line and result ({name})"] = await cpu_per_call(
            sync_step(
                lambda ln=line, d=dumped: (
                    mcp_types.jsonrpc_message_adapter.validate_json(ln, by_name=False),
                    mcp_types.CallToolResult.model_validate(d),
                )
            )
        )
    return out


async def _writer_cpu(
    chain: Callable[[ToolCall], Awaitable[ToolResult]], call: ToolCall
) -> tuple[float, float]:
    per_call = []
    for _ in range(5):
        main0, proc0 = time.thread_time(), time.process_time()
        for _ in range(BATCH):
            await chain(call)
        await anyio.sleep(0.12)  # let the writer drain this batch
        main1, proc1 = time.thread_time(), time.process_time()
        per_call.append(((proc1 - proc0) - (main1 - main0)) / BATCH * 1e6)
    return round(min(per_call), 1), round(statistics.median(per_call), 1)


# ---- event-loop callbacks and stdio writes ----------------------------------------------


async def loop_callbacks(mode: str, calls: int) -> float:
    """Event-loop callbacks per call over the memory transport."""
    loop = asyncio.get_running_loop()
    gateway = InProcessGateway()
    async with gateway.session(noop_server(), SERVER, mode) as session:  # type: ignore[arg-type]
        for _ in range(50):
            await session.client.call_tool(TOOL, {"size": 1024})
        counter = {"n": 0}
        original = loop.call_soon

        def counting(*args: object, **kwargs: object) -> object:
            counter["n"] += 1
            return original(*args, **kwargs)  # type: ignore[arg-type]

        loop.call_soon = counting  # type: ignore[method-assign]
        try:
            for _ in range(calls):
                await session.client.call_tool(TOOL, {"size": 1024})
        finally:
            loop.call_soon = original  # type: ignore[method-assign]
    return counter["n"] / calls


async def parts(size: int, scratch: Path) -> None:
    for mode in ("passthrough", "B"):
        n = await loop_callbacks(mode, 500)
        print(json.dumps({"loop_callbacks_per_call": mode, "value": round(n, 2)}))
    measured = await relay_over_proxy(size)
    measured.update(await in_process(size, scratch))
    for name, (low, mid) in measured.items():
        print(json.dumps({"part": name, "min_us": low, "median_us": mid, "load1": load1()}))


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--calls", type=int, default=2000)
    parser.add_argument("--size", type=int, default=1024)
    parser.add_argument("--scratch", type=Path, default=Path("tmp/attribute"))
    parser.add_argument("--end-to-end-only", action="store_true")
    args = parser.parse_args()
    args.scratch.mkdir(parents=True, exist_ok=True)
    print(json.dumps({"load1_start": load1(), "cpus": os.cpu_count()}))
    if not args.end_to_end_only:
        await parts(args.size, args.scratch)
    rows: dict[str, list[dict[str, object]]] = {"floor": [], "gateway": []}
    for _ in range(args.rounds):
        for variant in ("floor", "gateway"):
            row = await end_to_end(variant, args.calls, args.size, args.scratch)
            rows[variant].append(row)
            print(json.dumps(row))
    summary = {
        variant: {
            key: statistics.median(float(r[key]) for r in got)  # type: ignore[arg-type]
            for key in (
                "p50_us",
                "p99_us",
                "child_cpu_us",
                "child_sys_us",
                "client_cpu_us",
                "load1",
            )
        }
        for variant, got in rows.items()
    }
    print(json.dumps({"median_of_rounds": summary}))


if __name__ == "__main__":
    anyio.run(main)
