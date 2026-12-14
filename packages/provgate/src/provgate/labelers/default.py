"""The default labeler: result labels written in the tool's sink spec.

Responsibility: label a result from ``ToolSpec.result`` (the whole result) and
``ToolSpec.result_paths`` (parts of it), compiled once per tool at startup.
Output keeps a trusted integrity only when the spec says ``trusted`` and the
tool is pinned; otherwise every entry is lowered to ``untrusted``.
``pinned_result_labels`` is that rule for a pinned tool, so other consumers
of a spec (benchmark baselines) can apply exactly the labels the gateway
applies. When the spec has ``result_readers`` (ADR 0064), the readers of
each item are then read from the result by :class:`ItemReaders`; that is the
only part of the result it reads. The text rendering (``$['content']``) is
then raised to at least the join of every label inside the structured
content (:func:`cover_rendering`). It must not read any upstream label.
"""

from __future__ import annotations

from mcp_relay.types import ToolCall, ToolResult

from provgate.config import ToolSpec
from provgate.jsonpath import Path
from provgate.labelers.base import UNTRUSTED_CAP, PinView, label_map
from provgate.labelers.readers import ItemReaders
from provgate.labelmap import LabelMap
from provgate.labels import Label

_CONTENT: Path = ("content",)
_STRUCTURED: Path = ("structuredContent",)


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
        if self._readers is not None:
            labels = self._readers.apply(labels, result)
        return cover_rendering(labels)


def cover_rendering(labels: LabelMap) -> LabelMap:
    """``labels`` with the text rendering (``$['content']`` and every entry under it)
    at least the join of every entry under ``$['structuredContent']``.

    The text is a rendering of the structured content, so a field the spec marks
    secret inside it is in the text too, although the text inherits only the root.
    Nothing changes when the rendering already covers it.
    """
    structured = [label for path, label in labels.entries if path[:1] == _STRUCTURED]
    if not structured:
        return labels
    whole = Label.join_all(structured)
    rendering = [_CONTENT, *(p for p, _ in labels.entries if p[:1] == _CONTENT and p != _CONTENT)]
    raised = {
        path: labels.own_at(path).join(whole)
        for path in rendering
        if not whole.flows_to(labels.own_at(path))
    }
    if not raised:
        return labels
    return label_map(labels.root, {**labels.as_dict(), **raised})
