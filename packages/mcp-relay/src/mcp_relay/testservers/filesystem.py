"""Filesystem test server: read_file, list_dir and write_file under one root.

Responsibility: serve files below a root directory given by ``--root`` or the
``PROVGATE_FS_ROOT`` environment variable; paths that resolve outside the
root are refused with an error result. It must not follow paths out of the
root and must not be used outside tests.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mcp_relay.testservers import _cli

ROOT_ENV: Final = "PROVGATE_FS_ROOT"


def _inside(root: Path, relative: str) -> Path:
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise ToolError("path is outside the root")
    return target


def build(root: Path | str) -> FastMCP:
    base = Path(root).resolve()
    server = FastMCP("filesystem")

    @server.tool
    def read_file(path: str) -> str:
        """Read a UTF-8 text file below the root."""
        return _inside(base, path).read_text(encoding="utf-8")

    @server.tool
    def list_dir(path: str = ".") -> list[str]:
        """List the entries of a directory below the root, sorted."""
        return sorted(entry.name for entry in _inside(base, path).iterdir())

    @server.tool
    def write_file(path: str, content: str) -> str:
        """Write a UTF-8 text file below the root."""
        _inside(base, path).write_text(content, encoding="utf-8")
        return "written"

    return server


def main(argv: Sequence[str]) -> None:  # pragma: no cover - blocks serving
    transport = _cli.parse(argv)
    root = transport.root or os.environ.get(ROOT_ENV) or "."
    _cli.run(build(root), argv)


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1:])
