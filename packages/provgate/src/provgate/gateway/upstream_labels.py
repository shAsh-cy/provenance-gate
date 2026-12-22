"""Labels an upstream server attached to its own result (invariant I10).

Responsibility: read every supported upstream label format from a result and
combine it with the gateway's own label map. Two policies, chosen per call by
the labelling stage:

- ``restrict``: every upstream map is joined into the gateway's map, so it
  can lower integrity, raise confidentiality and shrink readers, never the
  reverse. This is the rule for every server that is not pinned with
  ``trust_labels: true``.
- ``trusting`` (pinned server with ``trust_labels``): the authoritative
  formats (fides-gateway, Agent Framework) replace the gateway's map; hint
  formats (SEP-1913) still only restrict.

A label block that is present but malformed lowers the whole result to
``untrusted``; it is never ignored. A label with too many readers becomes TOP
(``readerbound``). It must not label anything the upstream
did not send, and must not raise integrity above ``trusted_tool``: the
fides-gateway extension can name ``trusted_user`` (ADR 0056), so trusted
upstream maps are capped at ``trusted_tool``. Only the mode A client speaks
for the user.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import suppress
from typing import Protocol

from mcp_relay.types import JsonObject, ToolResult

from provgate.codecs.base import CodecError, LabelCodec
from provgate.gateway.readerbound import bounded_map
from provgate.labelers.base import UNTRUSTED_CAP
from provgate.labelmap import LabelMap
from provgate.labels import ANY, Confidentiality, Integrity, Label

TOOL_CAP = LabelMap.whole(Label(Integrity.TRUSTED_TOOL, Confidentiality.PUBLIC, ANY))
"""Restricting with this lowers ``trusted_user`` to ``trusted_tool`` and changes nothing else."""


class LabelReader(Protocol):
    name: str

    def read(self, result: ToolResult) -> LabelMap | None:
        """The labels this format carries, None when absent. Raises CodecError."""
        ...


class MetaReader:
    """Adapts a ``_meta`` codec to a reader of whole results."""

    __slots__ = ("_codec", "name")

    def __init__(self, codec: LabelCodec) -> None:
        self._codec = codec
        self.name = codec.name

    def read(self, result: ToolResult) -> LabelMap | None:
        return self._codec.decode(result.meta)


def _read_all(readers: Sequence[LabelReader], result: ToolResult) -> tuple[list[LabelMap], int]:
    """Decoded maps and the number of formats present but malformed."""
    maps: list[LabelMap] = []
    malformed = 0
    for reader in readers:
        try:
            found = reader.read(result)
        except CodecError:
            malformed += 1
            continue
        if found is not None:
            maps.append(bounded_map(found))
    return maps, malformed


def _restrict_all(base: LabelMap, maps: Sequence[LabelMap]) -> LabelMap:
    for found in maps:
        base = base.restrict(found)
    return base


class UpstreamLabels:
    __slots__ = ("_authoritative", "_hints")

    def __init__(self, authoritative: Sequence[LabelReader], hints: Sequence[LabelReader]) -> None:
        self._authoritative = tuple(authoritative)
        self._hints = tuple(hints)

    def oversized(self, result: ToolResult) -> bool:
        """Whether a label the server sent names more readers than a label may have."""
        for reader in (*self._authoritative, *self._hints):
            with suppress(CodecError):
                found = reader.read(result)
                if found is not None and bounded_map(found) is not found:
                    return True
        return False

    def restrict(self, own: LabelMap, result: ToolResult) -> LabelMap:
        maps, malformed = _read_all((*self._authoritative, *self._hints), result)
        return _restrict_all(own, maps + [UNTRUSTED_CAP] * malformed)

    def trusting(self, own: LabelMap, result: ToolResult) -> LabelMap:
        maps, malformed = _read_all(self._authoritative, result)
        if malformed:
            base = own.restrict(UNTRUSTED_CAP)
        elif maps:
            base = _restrict_all(maps[0].restrict(TOOL_CAP), maps[1:])
        else:
            base = own
        hints, hint_malformed = _read_all(self._hints, result)
        return _restrict_all(base, hints + [UNTRUSTED_CAP] * hint_malformed)


def strip_keys(meta: JsonObject, keys: frozenset[str], prefix: str) -> JsonObject:
    """``meta`` without ``keys`` and without any key starting with ``prefix``."""
    return {k: v for k, v in meta.items() if k not in keys and not k.startswith(prefix)}
