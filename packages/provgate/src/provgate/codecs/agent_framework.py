"""Codec for the Agent Framework ``_meta["ifc"]`` convention (read and write).

Wire shape, as read by ``agent_framework.security._label_from_mcp_meta`` in
agent-framework-core 1.26.0: one label for the whole result,
``_meta["ifc"] = {"integrity": "trusted" | "untrusted", "confidentiality":
"public" | "private" | "user_identity"}``. For ``user_identity`` we also write
``"metadata": {"agent_framework.security.principals": [{"tenant_id",
"user_id"}]}``, the shape ``ContentLabel.to_dict`` produces. The installed
``_label_from_mcp_meta`` ignores ``metadata``, so an Agent Framework client
sees ``user_identity`` without principals; our decoder reads them when present.

Mapping (documented in docs/INTEROP.md):

- ``trusted_user`` and ``trusted_tool`` encode as ``trusted``; ``trusted``
  decodes as ``trusted_tool``.
- Readers ANY with ``public`` encode as ``public``; ANY with ``user`` or
  ``secret`` as ``private``; a non-empty reader set as ``user_identity`` with
  one principal per reader (tenant ``provgate``); an empty reader set as
  ``private``.
- Decoding takes the most restrictive preimage: ``private`` is ``secret`` with
  no readers; ``user_identity`` is ``secret`` with the principals as readers
  (a principal of another tenant becomes ``tenant/user``, which matches no
  local recipient).

This module must not decide whether decoded labels are trusted.
"""

from __future__ import annotations

from mcp_relay.types import JsonObject, JsonValue

from provgate.codecs.base import CodecError
from provgate.labelmap import LabelMap
from provgate.labels import ANY, Confidentiality, Integrity, Label, Readers

IFC_KEY = "ifc"
PRINCIPALS_KEY = "agent_framework.security.principals"
TENANT = "provgate"

_INTEGRITY = {"trusted": Integrity.TRUSTED_TOOL, "untrusted": Integrity.UNTRUSTED}
_NO_READERS = Readers(frozenset())


class AgentFrameworkCodec:
    name = "agent-framework"
    experimental = False

    def decode(self, meta: JsonObject) -> LabelMap | None:
        block = meta.get(IFC_KEY)
        if block is None:
            return None
        if not isinstance(block, dict):
            raise CodecError("ifc block must be an object")
        integrity = _INTEGRITY.get(_text(block.get("integrity")))
        if integrity is None:
            raise CodecError("ifc integrity must be trusted or untrusted")
        return LabelMap.whole(_decode_confidentiality(integrity, block))

    def encode(self, labels: LabelMap) -> JsonObject:
        label = labels.whole_label()
        block: JsonObject = {
            "integrity": "untrusted" if label.integrity == Integrity.UNTRUSTED else "trusted",
            "confidentiality": _confidentiality_name(label),
        }
        names = label.readers.sorted()
        if names:
            principals: list[JsonValue] = [{"tenant_id": TENANT, "user_id": n} for n in names]
            block["metadata"] = {PRINCIPALS_KEY: principals}
        return {IFC_KEY: block}


def _text(value: JsonValue) -> str:
    return value if isinstance(value, str) else ""


def _confidentiality_name(label: Label) -> str:
    names = label.readers.sorted()
    if names is None:
        return "public" if label.confidentiality == Confidentiality.PUBLIC else "private"
    return "user_identity" if names else "private"


def _decode_confidentiality(integrity: Integrity, block: JsonObject) -> Label:
    name = block.get("confidentiality")
    if name == "public":
        return Label(integrity, Confidentiality.PUBLIC, ANY)
    if name == "private":
        return Label(integrity, Confidentiality.SECRET, _NO_READERS)
    if name == "user_identity":
        return Label(integrity, Confidentiality.SECRET, _principals(block.get("metadata")))
    raise CodecError("ifc confidentiality must be public, private or user_identity")


def _principals(metadata: JsonValue) -> Readers:
    """Readers from the principal list; none at all when the list is absent."""
    if metadata is None:
        return _NO_READERS
    if not isinstance(metadata, dict):
        raise CodecError("ifc metadata must be an object")
    raw = metadata.get(PRINCIPALS_KEY)
    if raw is None:
        return _NO_READERS
    if not isinstance(raw, list):
        raise CodecError("ifc principals must be a list")
    return Readers(frozenset(_principal_name(item) for item in raw))


def _principal_name(item: JsonValue) -> str:
    if not isinstance(item, dict) or set(item) != {"tenant_id", "user_id"}:
        raise CodecError("ifc principal must have exactly tenant_id and user_id")
    tenant, user = item["tenant_id"], item["user_id"]
    if not isinstance(tenant, str) or not isinstance(user, str) or not tenant or not user:
        raise CodecError("ifc principal identifiers must be non-empty strings")
    return user if tenant == TENANT else f"{tenant}/{user}"
