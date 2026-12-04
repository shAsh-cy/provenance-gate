"""Phase 0 spike: passthrough cost of a FastMCP proxy against a raw MCP SDK proxy.

Measures a no-op tool call, median of RUNS runs of N calls each, for:
in-memory direct, in-memory through a proxy, stdio direct and through a proxy,
Streamable HTTP direct and through a proxy; once with the MCP SDK low-level
Server and once with FastMCP. Prints a table and writes bench/perf/spike.json.
The decision it informs is ADR 0009.
"""

import json
import os
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

import anyio
from mcp import Client, StdioServerParameters

HERE = Path(__file__).resolve().parent
RUNS = int(os.environ.get("SPIKE_RUNS", "5"))
N = int(os.environ.get("SPIKE_CALLS", "500"))
WARMUP = 50


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _measure(client: Client) -> tuple[float, float, float]:
    for _ in range(WARMUP):
        await client.call_tool("noop", {})
    samples = []
    start = time.perf_counter()
    for _ in range(N):
        t = time.perf_counter()
        await client.call_tool("noop", {})
        samples.append(time.perf_counter() - t)
    total = time.perf_counter() - start
    samples.sort()
    return samples[N // 2] * 1e6, samples[int(N * 0.99)] * 1e6, N / total


async def run_memory(impl: str, role: str) -> tuple[float, float, float]:
    sys.path.insert(0, str(HERE))
    import spike_servers as s

    if impl == "raw":
        upstream = s.raw_upstream()
        if role == "direct":
            async with Client(upstream) as c:
                return await _measure(c)
        async with Client(upstream) as upc:
            import mcp_types as types
            from mcp.server import Server

            async def lt(ctx: object, p: object) -> types.ListToolsResult:
                return await upc.list_tools()

            async def ct(ctx: object, p: types.CallToolRequestParams) -> types.CallToolResult:
                return await upc.call_tool(p.name, p.arguments or {})

            async with Client(Server("proxy", on_list_tools=lt, on_call_tool=ct)) as c:
                return await _measure(c)
    from fastmcp import Client as FClient
    from fastmcp.server import create_proxy

    srv = s.fastmcp_upstream()
    target = srv if role == "direct" else create_proxy(srv, name="proxy")
    async with FClient(target) as fc:
        return await _measure(fc)  # type: ignore[arg-type]


async def run_stdio(impl: str, role: str) -> tuple[float, float, float]:
    params = StdioServerParameters(
        command=sys.executable, args=[str(HERE / "spike_servers.py"), impl, role, "stdio"]
    )
    async with Client(params) as c:
        return await _measure(c)


async def run_http(impl: str, role: str) -> tuple[float, float, float]:
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(HERE / "spike_servers.py"), impl, role, "http", str(port)]
    )
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
                break
            except OSError:
                time.sleep(0.1)
        async with Client(f"http://127.0.0.1:{port}/mcp") as c:
            return await _measure(c)
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def spread(values: list[float]) -> dict[str, float]:
    return {
        "median": round(statistics.median(values), 1),
        "min": round(min(values), 1),
        "max": round(max(values), 1),
    }


def main() -> None:
    runners = {"memory": run_memory, "stdio": run_stdio, "http": run_http}
    results = []
    for transport, runner in runners.items():
        for impl in ("raw", "fastmcp"):
            for role in ("direct", "proxy"):
                runs = [anyio.run(runner, impl, role) for _ in range(RUNS)]
                row = {
                    "transport": transport,
                    "impl": impl,
                    "role": role,
                    "p50_us": spread([r[0] for r in runs]),
                    "p99_us": spread([r[1] for r in runs]),
                    "rps": spread([r[2] for r in runs]),
                }
                results.append(row)
                print(
                    f"{transport:7} {impl:8} {role:7} p50 {row['p50_us']['median']:9.1f} us  "
                    f"p99 {row['p99_us']['median']:9.1f} us  {row['rps']['median']:8.0f} rps",
                    flush=True,
                )
    out = {"runs": RUNS, "calls_per_run": N, "python": sys.version.split()[0], "results": results}
    (HERE / "spike.json").write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
