"""Command line shared by the test servers: ``--stdio`` (default) or ``--http PORT``.

Responsibility: parse the transport choice (and ``--root DIR`` for the
filesystem server) and run a FastMCP server on it, bound to 127.0.0.1 for HTTP
with stateless JSON responses. It must not build servers.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass

from fastmcp import FastMCP


@dataclass(frozen=True, slots=True)
class Transport:
    """``port`` is ``None`` for stdio. ``root`` is the filesystem server's root, if given."""

    port: int | None
    root: str | None = None


def parse(argv: Sequence[str]) -> Transport:
    parser = argparse.ArgumentParser(add_help=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--stdio", action="store_true")
    group.add_argument("--http", type=int, metavar="PORT")
    parser.add_argument("--root", metavar="DIR")
    args = parser.parse_args(list(argv))
    return Transport(port=args.http, root=args.root)


def run(server: FastMCP, argv: Sequence[str]) -> None:  # pragma: no cover - blocks serving
    transport = parse(argv)
    if transport.port is None:
        server.run(transport="stdio", show_banner=False)
        return
    server.run(
        transport="http",
        host="127.0.0.1",
        port=transport.port,
        show_banner=False,
        log_level="error",
        stateless_http=True,
        json_response=True,
    )
