"""Shared pieces of the result labelers.

Responsibility: the ``PinView`` seam labelers use to ask whether a tool is
pinned, and small helpers to build label maps from computed entries. It must
not perform I/O or know about any particular upstream server.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from provgate.jsonpath import Path, format_path
from provgate.labelmap import LabelMap
from provgate.labels import UNTRUSTED_PUBLIC, Label

UNTRUSTED_CAP = LabelMap.whole(UNTRUSTED_PUBLIC)
"""Restricting with this lowers every entry to ``untrusted`` and changes nothing else."""


class PinView(Protocol):
    def tool_pinned(self, server_id: str, tool: str) -> bool:
        """True when the server is pinned and ``tool`` is unchanged since approval."""
        ...


def label_map(root: Label, entries: Mapping[Path, Label]) -> LabelMap:
    """A label map with ``root`` at ``$`` and ``entries`` below it."""
    merged = {(): root, **{p: lab for p, lab in entries.items() if p}}
    ordered = sorted(merged.items(), key=lambda kv: (len(kv[0]), format_path(kv[0])))
    return LabelMap(tuple(ordered))
