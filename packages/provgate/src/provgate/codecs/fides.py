"""Codec for the fides-gateway label convention (primary; read and write).

Wire shape: ``_meta["com.github.ifc/labels"]`` maps RFC 9535 singular JSONPath
strings (``$`` is the whole-result fallback) to
``{"integrity": "trusted" | "untrusted", "confidentiality": [readers]}`` where
the reader list ``["public"]`` means anyone.

Mapping (documented in docs/INTEROP.md):

- ``trusted_user`` and ``trusted_tool`` encode as ``trusted``. Our extension
  key (below) carries the exact integrity; without it ``trusted`` decodes as
  ``trusted_tool``. The extension refines ``trusted`` only: it can name
  ``trusted_user`` or lower to ``untrusted``, and is ignored on ``untrusted``
  entries, so it never raises what fides-gateway itself says (ADR 0056).
- Public data readable by anyone encodes as ``["public"]``; a reader set as its
  sorted list. A principal named ``public``, or any name that starts with
  ``~``, is written with one more leading ``~`` and the decoder removes one,
  so a reader set never reads back as anyone. A bare ``public`` on the wire
  always means anyone.
- fides-gateway has no confidentiality levels. Non-public data with readers ANY
  encodes as ``[]`` (no reader), so a fides-gateway consumer sees it as
  maximally confidential rather than public.
- Keys that spell the same path (``$.a.b`` and ``$['a']['b']``) are one entry:
  their labels are joined, and so are their extension entries (the higher
  level, ANY only if every key says so, the lower integrity).
- We carry the exact level, the ANY marker and the exact integrity in our own
  key ``_meta["io.github.shash-cy.provgate/confidentiality"]`` (path to
  ``{"level": ..., "any": bool, "integrity": ...}``). Without it, a reader list other than
  ``["public"]`` decodes as ``secret``: the most restrictive preimage.
- The extension never makes an entry public data that anyone may read unless
  the block says ``["public"]``. On an entry with no reader (``[]``) its ANY
  marker is read only with a level above ``public``, the only way the encoder
  writes it; ``public`` with ANY there contradicts the block and decodes as
  the block alone reads it, ``secret`` with no reader (the more restrictive
  of the two readings).

This module must not decide whether decoded labels are trusted.
"""

from __future__ import annotations

from mcp_relay.types import JsonObject, JsonValue

from provgate.codecs.base import CodecError
from provgate.jsonpath import JsonPathError, Path, format_path, parse
from provgate.labelmap import LabelMap
from provgate.labels import ANY, Confidentiality, Integrity, Label, Readers

LABELS_KEY = "com.github.ifc/labels"
CONF_KEY = "io.github.shash-cy.provgate/confidentiality"
PUBLIC_READER = "public"
ESCAPE = "~"


class FidesCodec:
    name = "fides-gateway"
    experimental = False

    def decode(self, meta: JsonObject) -> LabelMap | None:
        block = meta.get(LABELS_KEY)
        if block is None:
            return None
        if not isinstance(block, dict) or not block:
            raise CodecError("label block must be a non-empty object")
        extensions = _extensions(meta.get(CONF_KEY))
        integrities = _integrities(meta.get(CONF_KEY))
        entries: dict[Path, Label] = {}
        for key, raw in block.items():
            try:
                path = parse(key)
            except JsonPathError as exc:
                raise CodecError("label key is not a singular JSONPath") from exc
            key_path = format_path(path)
            label = _refine(_decode_label(raw, extensions.get(key_path)), integrities.get(key_path))
            # Two keys that spell the same path (``$.a`` and ``$['a']``) are joined.
            entries[path] = entries[path].join(label) if path in entries else label
        if () not in entries:
            entries[()] = Label.join_all(entries.values())
        return LabelMap(
            tuple(sorted(entries.items(), key=lambda kv: (len(kv[0]), format_path(kv[0]))))
        )

    def encode(self, labels: LabelMap) -> JsonObject:
        block: JsonObject = {}
        extensions: JsonObject = {}
        for path, label in labels.string_items():
            block[path] = {
                "integrity": "untrusted" if label.integrity == Integrity.UNTRUSTED else "trusted",
                "confidentiality": _encode_readers(label),
            }
            extensions[path] = {
                "level": label.confidentiality.wire,
                "any": label.readers.is_any,
                "integrity": label.integrity.wire,
            }
        return {LABELS_KEY: block, CONF_KEY: extensions}


def _encode_readers(label: Label) -> list[JsonValue]:
    if label.readers.principals is not None:
        return [_encode_name(name) for name in sorted(label.readers.principals)]
    if label.confidentiality == Confidentiality.PUBLIC:
        return [PUBLIC_READER]
    return []


def _encode_name(name: str) -> str:
    if name == PUBLIC_READER or name.startswith(ESCAPE):
        return ESCAPE + name
    return name


def _decode_name(name: str) -> str:
    return name.removeprefix(ESCAPE)


def _extensions(raw: JsonValue) -> dict[str, tuple[Confidentiality, bool]]:
    """Our per-path extension: exact level and the readers-ANY marker. Bad entries are ignored."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, tuple[Confidentiality, bool]] = {}
    for key, value in raw.items():
        if not isinstance(value, dict):
            continue
        level, any_marker = value.get("level"), value.get("any")
        if not isinstance(level, str) or level.upper() not in Confidentiality.__members__:
            continue
        try:
            path = format_path(parse(key))
        except JsonPathError:
            continue
        found = (Confidentiality.from_wire(level), any_marker is True)
        seen = out.get(path)
        # Aliased keys for one path: the higher level, ANY only if both say so.
        out[path] = found if seen is None else (max(seen[0], found[0]), seen[1] and found[1])
    return out


def _integrities(raw: JsonValue) -> dict[str, Integrity]:
    """Our per-path exact integrity. Bad entries are ignored."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Integrity] = {}
    for key, value in raw.items():
        if not isinstance(value, dict):
            continue
        integrity = value.get("integrity")
        if not isinstance(integrity, str) or integrity.upper() not in Integrity.__members__:
            continue
        try:
            path = format_path(parse(key))
        except JsonPathError:
            continue
        found = Integrity.from_wire(integrity)
        # Aliased keys for one path: the lower integrity.
        out[path] = min(out.get(path, found), found)
    return out


def _refine(label: Label, integrity: Integrity | None) -> Label:
    """Apply the exact integrity to a ``trusted`` entry; an ``untrusted`` one stays."""
    if integrity is None or label.integrity == Integrity.UNTRUSTED:
        return label
    return Label(integrity, label.confidentiality, label.readers)


def _decode_label(raw: JsonValue, extension: tuple[Confidentiality, bool] | None) -> Label:
    if not isinstance(raw, dict):
        raise CodecError("label entry must be an object")
    integrity_raw = raw.get("integrity")
    if integrity_raw == "trusted":
        integrity = Integrity.TRUSTED_TOOL
    elif integrity_raw == "untrusted":
        integrity = Integrity.UNTRUSTED
    else:
        raise CodecError("integrity must be trusted or untrusted")
    readers_raw = raw.get("confidentiality")
    if not isinstance(readers_raw, list) or not all(isinstance(r, str) for r in readers_raw):
        raise CodecError("confidentiality must be a list of reader names")
    if PUBLIC_READER in readers_raw:
        # The extension can only raise the level of public data, never lower it.
        level = extension[0] if extension is not None else Confidentiality.PUBLIC
        return Label(integrity, level, ANY)
    names = frozenset(_decode_name(str(r)) for r in readers_raw)
    if extension is None:
        return Label(integrity, Confidentiality.SECRET, Readers(names))
    level, any_marker = extension
    if any_marker and not names:
        if level == Confidentiality.PUBLIC:
            # Public data anyone may read is ``["public"]`` on the wire, so this
            # extension contradicts the block, and the block alone decides.
            return Label(integrity, Confidentiality.SECRET, Readers(names))
        return Label(integrity, level, ANY)
    return Label(integrity, level, Readers(names))
