"""No-op test server: one tool that returns ``ok``.

Responsibility: the smallest possible upstream, for latency floors and
wiring tests. It must not do anything else.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

from fastmcp import FastMCP

from mcp_relay.testservers import _cli


def build() -> FastMCP:
    server = FastMCP("noop")

    @server.tool
    def noop() -> str:
        """Do nothing."""
        return "ok"

    return server


def main(argv: Sequence[str]) -> None:  # pragma: no cover - blocks serving
    _cli.run(build(), argv)


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
