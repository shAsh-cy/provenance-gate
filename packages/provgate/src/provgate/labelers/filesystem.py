"""Labeler for filesystem tools.

Responsibility: label file contents ``trusted_tool`` when every path the call
names lies under one of the operator's trusted roots, and ``untrusted``
otherwise; confidentiality is ``user`` with readers ``{principal}``. Paths are
compared lexically after normalisation (``..`` collapsed); relative paths are
never trusted. It must not touch the filesystem: the upstream server, often in
a sandbox, may see a different tree, so resolving links here would be wrong.
A symbolic link inside a trusted root that points outside it is a documented
limitation; keep writable, attacker-reachable trees out of trusted roots.
"""

from __future__ import annotations

import posixpath
from collections.abc import Sequence

from mcp_relay.types import JsonValue, ToolCall, ToolResult

from provgate.config import ToolSpec
from provgate.labelmap import LabelMap
from provgate.labels import Confidentiality, Integrity, Label, Readers

DEFAULT_PATH_ARGS = ("path", "paths", "source", "destination")


class FilesystemLabeler:
    __slots__ = ("_path_args", "_trusted", "_untrusted", "roots")

    def __init__(
        self,
        trusted_roots: Sequence[str],
        principal: str,
        path_args: Sequence[str] = DEFAULT_PATH_ARGS,
    ) -> None:
        self.roots = tuple(_normal(r) for r in trusted_roots if posixpath.isabs(r))
        self._path_args = tuple(path_args)
        readers = Readers.of(principal)
        self._trusted = LabelMap.whole(Label(Integrity.TRUSTED_TOOL, Confidentiality.USER, readers))
        self._untrusted = LabelMap.whole(Label(Integrity.UNTRUSTED, Confidentiality.USER, readers))

    def label(self, call: ToolCall, result: ToolResult, spec: ToolSpec) -> LabelMap:
        paths = [p for name in self._path_args for p in _strings(call.arguments.get(name))]
        if paths and all(self.under_trusted_root(p) for p in paths):
            return self._trusted
        return self._untrusted

    def under_trusted_root(self, path: str) -> bool:
        if not posixpath.isabs(path):
            return False
        normal = _normal(path)
        return any(normal == root or normal.startswith(_dir(root)) for root in self.roots)


def _normal(path: str) -> str:
    return posixpath.normpath(path)


def _dir(root: str) -> str:
    return root if root.endswith("/") else root + "/"


def _strings(value: JsonValue) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v if isinstance(v, str) else "" for v in value]
    return [] if value is None else [""]
