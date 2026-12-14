"""Per-item readers read from a result by JSONPath (ADR 0064).

Responsibility: compile a :class:`provgate.config.ResultReaders` once, and on
each result give every item (an object at ``items``, or each object of a list
there) a label whose readers are the configured principals plus the strings
the item names at its reader fields (a string, the strings of a list, or the
keys of an object). Integrity and confidentiality of an item are those the
label map already gives it; only readers are set. The root, which also
labels the text rendering of the result, becomes the join of the items
(readers intersected) with the root's own integrity and confidentiality. A
result without items keeps its labels. It must not raise integrity, lower
confidentiality, or read anything but the result.
"""

from __future__ import annotations

from mcp_relay.types import JsonObject, JsonValue, ToolResult

from provgate.config import ReaderField, ResultReaders
from provgate.jsonpath import Path, get, parse
from provgate.labelers.base import label_map
from provgate.labelmap import LabelMap
from provgate.labels import Label, Readers

type _Field = tuple[Path, bool]
"""A reader field: its path relative to the item, and whether it reads object keys."""


def _compile_field(field: ReaderField) -> _Field:
    return (parse(field.path), field.take == "keys")


class ItemReaders:
    """Compiled per-item readers of one tool. Holds no per-call state."""

    __slots__ = ("_fields", "_items", "_principals")

    def __init__(self, spec: ResultReaders) -> None:
        self._items: Path = parse(spec.items)
        self._fields = tuple(_compile_field(f) for f in spec.fields)
        self._principals = frozenset(spec.principals)

    def apply(self, labels: LabelMap, result: ToolResult) -> LabelMap:
        """``labels`` with readers set per item and the root set to the join of the items."""
        items = self._find(result)
        if not items:
            return labels
        entries = dict(labels.entries)
        for path, item in items:
            own = labels.own_at(path)
            entries[path] = Label(own.integrity, own.confidentiality, self._readers(item))
        joined = Label.join_all(entries[p] for p, _ in items)
        root = labels.root
        entries[()] = Label(
            min(root.integrity, joined.integrity),
            max(root.confidentiality, joined.confidentiality),
            joined.readers,
        )
        return label_map(entries[()], entries)

    def _find(self, result: ToolResult) -> list[tuple[Path, JsonObject]]:
        document: JsonObject = {
            "content": list(result.content),
            "structuredContent": result.structured_content,
        }
        try:
            node = get(document, self._items)
        except (KeyError, IndexError):
            return []
        if isinstance(node, dict):
            return [(self._items, node)]
        if isinstance(node, list):
            return [((*self._items, i), x) for i, x in enumerate(node) if isinstance(x, dict)]
        return []

    def _readers(self, item: JsonObject) -> Readers:
        found = set(self._principals)
        for path, keys in self._fields:
            found.update(_named(item, path, keys))
        return Readers(frozenset(found))


def _named(item: JsonObject, path: Path, keys: bool) -> list[str]:
    try:
        node: JsonValue = get(item, path)
    except (KeyError, IndexError):
        return []
    if keys:
        return list(node) if isinstance(node, dict) else []
    if isinstance(node, str):
        return [node]
    if isinstance(node, list):
        return [x for x in node if isinstance(x, str)]
    return []
