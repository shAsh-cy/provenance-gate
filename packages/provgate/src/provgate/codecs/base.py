"""The label codec interface.

Responsibility: translate between the internal LabelMap and one wire format
carried in a result's ``_meta``. ``decode`` returns None when the format is
absent; it raises CodecError when present but malformed. Decoders map every
wire value to the most restrictive internal label it could stand for, so a
decode never upgrades a label (invariant I11). Codecs must not decide whether
upstream labels are trusted: the gateway restricts with them (I10).
"""

from __future__ import annotations

from typing import Protocol

from mcp_relay.types import JsonObject

from provgate.labelmap import LabelMap


class CodecError(ValueError):
    """A label block is present but malformed."""


class LabelCodec(Protocol):
    name: str
    experimental: bool

    def decode(self, meta: JsonObject) -> LabelMap | None:
        """Read labels from a ``_meta`` object, or None when this format is absent."""
        ...

    def encode(self, labels: LabelMap) -> JsonObject:
        """``_meta`` entries carrying ``labels``, to be merged into the result's ``_meta``."""
        ...
