"""A bound on the readers of a label, which a server can choose.

Responsibility: replace a label with more than ``MAX_READERS`` readers, or with
a reader name longer than ``MAX_READER_CHARS``, by TOP, the most restrictive
label. Such a label would otherwise be stored in the context, written to disk
and copied into every event. It must not change any other label.
"""

from __future__ import annotations

from provgate.labelmap import LabelMap
from provgate.labels import TOP, Label

MAX_READERS = 256
MAX_READER_CHARS = 320
"""The longest e-mail address."""
OVERSIZED = (
    f"a result named more than {MAX_READERS} readers, or one of more than "
    f"{MAX_READER_CHARS} characters"
)


def bounded(label: Label) -> Label:
    names = label.readers.principals
    if names is None or (
        len(names) <= MAX_READERS and all(len(name) <= MAX_READER_CHARS for name in names)
    ):
        return label
    return TOP


def bounded_map(labels: LabelMap) -> LabelMap:
    if all(bounded(label) is label for _, label in labels):
        return labels
    return LabelMap(tuple((path, bounded(label)) for path, label in labels))
