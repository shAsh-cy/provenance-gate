"""Per-item readers read from a result by JSONPath (ADR 0064).

Responsibility: compile a :class:`provgate.config.ResultReaders` once, and on
each result give every item (an object at ``items``, or each object of a list
there) a label whose readers are the configured principals plus the strings
the item names at its reader fields (a string, the strings of a list, or the
keys of an object). Integrity and confidentiality of an item are those the
label map already gives it; only readers are set, and not on an item the
label map gives ``secret``, which keeps its readers. They replace readers the
spec left open (no reader named): the config refuses a spec that names
readers anywhere in a result it reads items from, so per-item readers never
replace a reader set the operator wrote. The parts of the result outside the
items (siblings of the items or of an ancestor, such as a ``note`` next to
``result``) keep the label the spec gives them: one that would inherit the
root gets that label as its own entry, so the item readers never reach it.
The root, which also labels the text rendering of the result, becomes the
join of every element at ``items`` and of every part outside them (readers
intersected): the object items with their readers, and any other element or
part with the label the spec gives it, so a plain value next to an object
item is never readable by the parties that item names. The root
keeps its own integrity and confidentiality bound. A result without object
items keeps its labels. It must not raise integrity, lower confidentiality,
or read anything but the result.
"""

from __future__ import annotations

from mcp_relay.types import JsonObject, JsonValue, ToolResult

from provgate.config import ReaderField, ResultReaders
from provgate.jsonpath import Path, get, is_prefix, parse
from provgate.labelers.base import label_map
from provgate.labelmap import LabelMap
from provgate.labels import UNPARSED_RECIPIENT, Confidentiality, Label, Readers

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
        """``labels`` with readers set per item, the parts outside the items pinned to
        their spec label, and the root set to the join of both."""
        document = _document(result)
        items, others = self._find(document)
        if not items:
            return labels
        entries = dict(labels.entries)
        for path, item in items:
            own = labels.own_at(path)
            entries[path] = own if _secret(own) else self._labelled(own, item)
        outside = [*others, *_outside(document, self._items)]
        for path in outside:
            if not any(p and is_prefix(p, path) for p, _ in labels.entries):
                entries[path] = labels.root
        joined = Label.join_all(
            [*(entries[p] for p, _ in items), *(labels.label_at(p) for p in outside)]
        )
        root = labels.root
        entries[()] = Label(
            min(root.integrity, joined.integrity),
            max(root.confidentiality, joined.confidentiality),
            joined.readers,
        )
        return label_map(entries[()], entries)

    def _find(self, document: JsonObject) -> tuple[list[tuple[Path, JsonObject]], list[Path]]:
        """The object items at ``items``, and the paths of the other elements of a list there."""
        try:
            node = get(document, self._items)
        except (KeyError, IndexError):
            return [], []
        if isinstance(node, dict):
            return [(self._items, node)], []
        if not isinstance(node, list):
            return [], []
        items = [((*self._items, i), x) for i, x in enumerate(node) if isinstance(x, dict)]
        others = [(*self._items, i) for i, x in enumerate(node) if not isinstance(x, dict)]
        return items, others

    def _labelled(self, own: Label, item: JsonObject) -> Label:
        return Label(own.integrity, own.confidentiality, self._readers(item))

    def _readers(self, item: JsonObject) -> Readers:
        found = set(self._principals)
        for path, keys in self._fields:
            found.update(_named(item, path, keys))
        return Readers(frozenset(found))


def _secret(label: Label) -> bool:
    """Secret data is never declassified (ADR 0063): an item labelled secret keeps
    its readers, whatever it names."""
    return label.confidentiality == Confidentiality.SECRET


def _document(result: ToolResult) -> JsonObject:
    return {"content": list(result.content), "structuredContent": result.structured_content}


def _outside(document: JsonObject, items: Path) -> list[Path]:
    """Paths of the siblings of ``items`` and of each of its ancestors: every part of
    the result outside the items, except the text rendering (``$['content']``),
    which the root labels."""
    found: list[Path] = []
    for depth in range(len(items)):
        parent, step = items[:depth], items[depth]
        try:
            node = get(document, parent)
        except (KeyError, IndexError):
            return found
        keys: list[str | int] = []
        if isinstance(node, dict):
            keys = [k for k in node if not (depth == 0 and k == "content")]
        elif isinstance(node, list):
            keys = list(range(len(node)))
        found += [(*parent, k) for k in keys if k != step]
    return found


def _found(item: JsonObject, path: Path, keys: bool) -> list[str]:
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


def _named(item: JsonObject, path: Path, keys: bool) -> list[str]:
    """Readers the item names at ``path``; never the unparsed recipient."""
    return [r for r in _found(item, path, keys) if r != UNPARSED_RECIPIENT]
