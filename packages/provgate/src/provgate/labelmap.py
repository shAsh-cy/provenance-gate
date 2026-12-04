"""Label maps: labels attached to the nodes of one JSON document.

Responsibility: hold the labels of one tool result (or one call), keyed by
normalized singular JSONPath, and answer "what is the label of this node" and
"what is the label of the whole document". It must not raise integrity: the
only combinators are restrict (join pointwise) and lookups.

Effective label of a node at path ``p``: the join of the nearest explicit label
at ``p`` or above it (falling back to ``$``) and every explicit label strictly
below ``p``. When maps are consistent (a parent is at least the join of its
descendants, the fides-gateway rule) this equals the explicit label.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from provgate.jsonpath import ROOT, Path, format_path, is_prefix, parse
from provgate.labels import BOTTOM, Label


@dataclass(frozen=True, slots=True)
class LabelMap:
    """Immutable mapping from parsed paths to labels. Always has a root entry."""

    entries: tuple[tuple[Path, Label], ...]

    @staticmethod
    def whole(label: Label) -> LabelMap:
        return LabelMap(((ROOT, label),))

    @staticmethod
    def from_strings(items: Mapping[str, Label], fallback: Label) -> LabelMap:
        """Build from string paths. ``fallback`` is used for ``$`` when absent."""
        parsed: dict[Path, Label] = {parse(k): v for k, v in items.items()}
        parsed.setdefault(ROOT, fallback)
        return LabelMap(tuple(sorted(parsed.items(), key=lambda kv: _sort_key(kv[0]))))

    def as_dict(self) -> dict[Path, Label]:
        return dict(self.entries)

    def __iter__(self) -> Iterator[tuple[Path, Label]]:
        return iter(self.entries)

    def string_items(self) -> list[tuple[str, Label]]:
        return [(format_path(p), lab) for p, lab in self.entries]

    @property
    def root(self) -> Label:
        for path, label in self.entries:
            if path == ROOT:
                return label
        return BOTTOM

    def whole_label(self) -> Label:
        """Join of every entry: the label of the document taken as a whole."""
        return Label.join_all(label for _, label in self.entries)

    def own_at(self, path: Path) -> Label:
        """The nearest explicit label at ``path`` or above it."""
        nearest: tuple[Path, Label] = (ROOT, self.root)
        for entry_path, label in self.entries:
            if is_prefix(entry_path, path) and len(entry_path) >= len(nearest[0]):
                nearest = (entry_path, label)
        return nearest[1]

    def label_at(self, path: Path) -> Label:
        """Effective label of the node at ``path`` (see module docstring)."""
        below = [
            label
            for entry_path, label in self.entries
            if entry_path != path and is_prefix(path, entry_path)
        ]
        return Label.join_all([self.own_at(path), *below])

    def restrict(self, other: LabelMap) -> LabelMap:
        """Pointwise join with ``other``: the result is at least as restrictive as both.

        For every path present in either map, the new entry is the join of the
        two maps' nearest explicit labels at that path. The effective label of
        any node in the result is then at least that node's effective label in
        each input.
        """
        paths = {p for p, _ in self.entries} | {p for p, _ in other.entries}
        merged = {p: self.own_at(p).join(other.own_at(p)) for p in paths}
        return LabelMap(tuple(sorted(merged.items(), key=lambda kv: _sort_key(kv[0]))))


def _sort_key(path: Path) -> tuple[int, str]:
    return (len(path), format_path(path))
