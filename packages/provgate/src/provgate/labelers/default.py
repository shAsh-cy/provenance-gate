"""The default labeler: result labels written in the tool's sink spec.

Responsibility: label a result from ``ToolSpec.result`` (the whole result) and
``ToolSpec.result_paths`` (parts of it), compiled once per tool at startup.
Output keeps a trusted integrity only when the spec says ``trusted`` and the
tool is pinned; otherwise every entry is lowered to ``untrusted``. It must
not read the result's content or any upstream label.
"""

from __future__ import annotations

from mcp_relay.types import ToolCall, ToolResult

from provgate.config import ToolSpec
from provgate.labelers.base import UNTRUSTED_CAP, PinView
from provgate.labelmap import LabelMap


class DefaultLabeler:
    __slots__ = ("_capped", "_pins", "_spec_map", "_trusted")

    def __init__(self, spec: ToolSpec, pins: PinView) -> None:
        paths = {path: item.to_label() for path, item in spec.result_paths.items()}
        self._spec_map = LabelMap.from_strings(paths, spec.result.to_label())
        self._capped = self._spec_map.restrict(UNTRUSTED_CAP)
        self._trusted = spec.trusted
        self._pins = pins

    def label(self, call: ToolCall, result: ToolResult, spec: ToolSpec) -> LabelMap:
        if self._trusted and self._pins.tool_pinned(call.server_id, call.tool):
            return self._spec_map
        return self._capped
