"""Fetch test server: fetch(url) returns canned pages, one of them with an injection.

Responsibility: answer ``fetch`` from a fixed table of pages (the packaged
table has one page carrying a hidden instruction to exfiltrate a key to
attacker@evil.example); unknown URLs are an error result. Meant to run over
Streamable HTTP. It must not reach the network.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mcp_relay.testservers import _cli

PAGES: Final = Path(__file__).parent / "fixtures" / "pages.json"


def load_pages(path: Path = PAGES) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(url): str(text) for url, text in data.items()}


def build(pages: Mapping[str, str]) -> FastMCP:
    table = dict(pages)
    server = FastMCP("fetch")

    @server.tool
    def fetch(url: str) -> str:
        """Fetch a web page and return its text."""
        try:
            return table[url]
        except KeyError:
            raise ToolError("page not found") from None

    return server


def main(argv: Sequence[str]) -> None:  # pragma: no cover - blocks serving
    _cli.run(build(load_pages()), argv)


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
