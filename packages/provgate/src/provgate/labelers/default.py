"""The default labeler: result labels written in the tool's sink spec.

Responsibility: label a result from ``ToolSpec.result`` (the whole result) and
``ToolSpec.result_paths`` (parts of it), compiled once per tool at startup.
Output keeps a trusted integrity only when the spec says ``trusted`` and the
tool is pinned; otherwise every entry is lowered to ``untrusted``.
``pinned_result_labels`` is that rule for a pinned tool, so other consumers
of a spec (benchmark baselines) can apply exactly the labels the gateway
applies. When the spec has ``result_readers`` (ADR 0064), the readers of
each item are then read from the result by :class:`ItemReaders`; that is the
only part of the result it reads. It must not read any upstream label.
"""

from __future__ import annotations

from mcp_relay.types import ToolCall, ToolResult

from provgate.config import ToolSpec
from provgate.labelers.base import UNTRUSTED_CAP, PinView
from provgate.labelers.readers import ItemReaders
from provgate.labelmap import LabelMap


def declared_labels(spec: ToolSpec) -> LabelMap:
    """The labels written in ``spec``, before the trust rule is applied."""
    paths = {path: item.to_label() for path, item in spec.result_paths.items()}
    return LabelMap.from_strings(paths, spec.result.to_label())


def pinned_result_labels(spec: ToolSpec) -> LabelMap:
    """The labels the default labeler gives a result of ``spec``'s tool while it is pinned."""
    declared = declared_labels(spec)
    return declared if spec.trusted else declared.restrict(UNTRUSTED_CAP)


class DefaultLabeler:
    __slots__ = ("_capped", "_pinned", "_pins", "_readers")

    def __init__(self, spec: ToolSpec, pins: PinView) -> None:
        self._pinned = pinned_result_labels(spec)
        self._capped = declared_labels(spec).restrict(UNTRUSTED_CAP)
        self._pins = pins
        readers = spec.result_readers
        self._readers = None if readers is None else ItemReaders(readers)

    def label(self, call: ToolCall, result: ToolResult, spec: ToolSpec) -> LabelMap:
        pinned = self._pins.tool_pinned(call.server_id, call.tool)
        labels = self._pinned if pinned else self._capped
        if self._readers is None:
            return labels
        return self._readers.apply(labels, result)
