"""Labeler for web fetch tools.

Responsibility: label everything a fetch-like tool returns ``untrusted``,
``public``, readable by anyone: page content is chosen by whoever controls the
page. It must not inspect the content.
"""

from __future__ import annotations

from mcp_relay.types import ToolCall, ToolResult

from provgate.config import ToolSpec
from provgate.labelmap import LabelMap
from provgate.labels import UNTRUSTED_PUBLIC

_WHOLE = LabelMap.whole(UNTRUSTED_PUBLIC)


class FetchLabeler:
    __slots__ = ()

    def label(self, call: ToolCall, result: ToolResult, spec: ToolSpec) -> LabelMap:
        return _WHOLE
