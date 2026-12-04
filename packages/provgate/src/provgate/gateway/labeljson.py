"""JSON form of a label for events, audit bodies and the mode A ``pc`` key.

Responsibility: ``{"integrity", "confidentiality", "readers"}`` with readers a
sorted list or null for ANY, matching ``$defs/label`` in
``schemas/events.schema.json``. Parsing raises ValueError on anything else.
It must not decide what a label means.
"""

from __future__ import annotations

from mcp_relay.types import JsonObject, JsonValue

from provgate.labels import ANY, Confidentiality, Integrity, Label, Readers


def label_json(label: Label) -> JsonObject:
    names = label.readers.sorted()
    readers: JsonValue = None if names is None else list(names)
    return {
        "integrity": label.integrity.wire,
        "confidentiality": label.confidentiality.wire,
        "readers": readers,
    }


def parse_label(value: JsonValue) -> Label:
    """A label from its JSON form. Raises ValueError when malformed."""
    if not isinstance(value, dict):
        raise ValueError("label must be an object")
    integrity, confidentiality = value.get("integrity"), value.get("confidentiality")
    if not isinstance(integrity, str) or integrity.upper() not in Integrity.__members__:
        raise ValueError("bad integrity")
    if not isinstance(confidentiality, str) or (
        confidentiality.upper() not in Confidentiality.__members__
    ):
        raise ValueError("bad confidentiality")
    return Label(
        Integrity.from_wire(integrity),
        Confidentiality.from_wire(confidentiality),
        _readers(value.get("readers")),
    )


def _readers(value: JsonValue) -> Readers:
    if value is None:
        return ANY
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("readers must be null or a list of strings")
    return Readers(frozenset(str(v) for v in value))
