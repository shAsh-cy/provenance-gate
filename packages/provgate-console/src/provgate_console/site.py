"""The built web app on disk.

Responsibility: read one file of the build by its request path. Every path
segment must be a plain name (no leading dot, separator, control or percent
character) and the resolved file must lie inside the build, so neither ``..``
nor a symbolic link leads out of it. It must not list directories or write.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

BUILD_COMMAND = "cd web && npm ci && npm run build"
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,254}")
_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}


@dataclass(frozen=True, slots=True)
class SiteFile:
    content: bytes
    media_type: str


class Site:
    __slots__ = ("_root",)

    def __init__(self, root: Path) -> None:
        self._root = root

    def is_built(self) -> bool:
        return (self._root / "index.html").is_file()

    def read(self, path: str) -> SiteFile | None:
        """The file at ``path`` (``index.html`` for an empty one), or None."""
        names = path.split("/") if path else ["index.html"]
        if not all(_NAME.fullmatch(name) for name in names):
            return None
        try:
            root = self._root.resolve(strict=True)
            file = root.joinpath(*names).resolve(strict=True)
            if not file.is_relative_to(root) or not file.is_file():
                return None
            content = file.read_bytes()
        except OSError:
            return None
        return SiteFile(content, _TYPES.get(file.suffix, "application/octet-stream"))
