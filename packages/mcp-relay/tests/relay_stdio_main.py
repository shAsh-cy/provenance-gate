"""A relay served over stdio, for the end-to-end test: ``relay_stdio_main.py FETCH_URL``.

Upstreams: the noop server over stdio, sandboxed, and the fetch server over
Streamable HTTP at FETCH_URL. A small interceptor stamps the context id into
each result's ``_meta`` so the test can check it stays fixed.
"""

import sys
from pathlib import Path

import anyio
import mcp_relay
from mcp_relay.interceptor import PassthroughInterceptor
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.sandbox.spec import SandboxSpec
from mcp_relay.server import ProcessContextResolver, RelayServer
from mcp_relay.transports import HttpUpstream, StdioUpstream

PACKAGES = Path(mcp_relay.__file__).resolve().parents[3]


class StampContext(PassthroughInterceptor):
    async def on_call(self, call, call_next):
        result = await call_next(call)
        return result.with_meta({"test/context": call.context_id})


def read_only() -> tuple[str, ...]:
    paths = {
        sys.prefix,
        sys.base_prefix,
        str(Path(sys.executable).resolve().parents[1]),
        str(PACKAGES),
        "/usr",
        "/lib",
        "/lib64",
        "/etc",
    }
    return tuple(sorted(p for p in paths if Path(p).exists()))


def main() -> None:
    sandbox = SandboxSpec(mode="required", network="none", read_only=read_only())
    registry = UpstreamRegistry(
        [
            StdioUpstream(
                "noop",
                sys.executable,
                ["-m", "mcp_relay.testservers.noop"],
                sandbox=sandbox,
                timeout_seconds=30,
            ),
            HttpUpstream("web", sys.argv[1], timeout_seconds=30),
        ]
    )
    relay = RelayServer(registry, [StampContext()], ProcessContextResolver("stdio-context"))
    anyio.run(relay.serve_stdio)


if __name__ == "__main__":
    main()
