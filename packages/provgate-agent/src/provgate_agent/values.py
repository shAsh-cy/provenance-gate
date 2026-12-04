"""Labelled runtime values.

Responsibility: :class:`Value` is a JSON value with its label; :class:`Slot` is
what a plan name is bound to: a JSON document with a label map, viewed at a
base path and raised by a floor label (``pc`` and the inputs at the time the
value was produced). Selecting a path keeps the fine-grained label of that
node (``LabelMap.label_at``). This module must not raise integrity: the only
label operation is ``Label.join``.
"""

from __future__ import annotations

from dataclasses import dataclass

from provgate.canonical import JsonObject, JsonValue, canonical_json
from provgate.jsonpath import Path, get
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, Label


@dataclass(frozen=True, slots=True)
class Value:
    data: JsonValue
    label: Label

    def raised(self, floor: Label) -> Value:
        return Value(self.data, self.label.join(floor))


@dataclass(frozen=True, slots=True)
class Slot:
    """A bound name. ``node`` is the provenance node id of the binding."""

    document: JsonValue
    labels: LabelMap
    base: Path
    floor: Label
    node: str

    @staticmethod
    def of(value: Value, node: str) -> Slot:
        return Slot(value.data, LabelMap.whole(value.label), (), BOTTOM, node)

    def select(self, path: Path) -> Value:
        """The value at ``path`` below the base. Raises KeyError when absent."""
        full = (*self.base, *path)
        return Value(get(self.document, full), self.labels.label_at(full).join(self.floor))

    def whole(self) -> Value:
        return self.select(())

    def view(self, path: Path, floor: Label, node: str) -> Slot:
        """A new binding for the node at ``path``, keeping fine-grained labels below it."""
        get(self.document, (*self.base, *path))
        return Slot(self.document, self.labels, (*self.base, *path), self.floor.join(floor), node)


def render(data: JsonValue) -> str:
    """Text form of a value in an answer: strings as they are, anything else as JSON."""
    return data if isinstance(data, str) else canonical_json(data)


def excerpt(data: JsonValue, limit: int) -> str:
    text = render(data)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def label_json(label: Label) -> JsonObject:
    """A label as JSON: readers null for ANY, else a sorted list (trace and ``pc`` wire form)."""
    readers = label.readers.sorted()
    return {
        "integrity": label.integrity.wire,
        "confidentiality": label.confidentiality.wire,
        "readers": None if readers is None else list(readers),
    }
