"""The external reference for the floor: a bare FastMCP proxy in front of the no-op server.

Responsibility: serve ``fastmcp.server.create_proxy`` in front of a FastMCP
no-op server in the same process, over stdio or Streamable HTTP. The no-op
tool returns the same text as ``provgate_bench.perf.servers.noop_server`` and
no structured content (FastMCP's proxy cannot take an SDK low-level server).
Run as ``python -m provgate_bench.perf.reference <stdio|http> [port]``. It is
reported next to the floor, never as the floor (ADR 0070): the gateway is not
built on FastMCP (ADR 0009). It must not add any interception, labelling or
logging.
"""

from __future__ import annotations

import sys

import anyio
from fastmcp import FastMCP
from fastmcp.server import create_proxy

from provgate_bench.perf.servers import TOOL, payload


def noop_upstream() -> FastMCP:
    upstream = FastMCP("noop")

    def noop(size: int = 0) -> str:
        return payload(size)

    upstream.tool(noop, name=TOOL, output_schema=None)
    return upstream


async def serve(transport: str, port: int) -> None:  # pragma: no cover - subprocess
    proxy = create_proxy(noop_upstream(), name="reference")
    if transport == "stdio":
        await proxy.run_async(transport="stdio", show_banner=False)
        return
    await proxy.run_async(
        transport="http",
        host="127.0.0.1",
        port=port,
        show_banner=False,
        log_level="error",
        stateless_http=True,
        json_response=True,
    )


if __name__ == "__main__":  # pragma: no cover - subprocess entry point
    anyio.run(serve, sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 0)
