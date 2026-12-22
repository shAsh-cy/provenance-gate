"""Audit record format and chain hashing.

Responsibility: the shape of one audit record and the hash that chains it to
its predecessor: ``hash = SHA-256(canonical(record without hash) || prev_hash)``
where ``prev_hash`` is also a field of the record. Verification of a sequence
of records lives here too. This module must not do I/O; the writer, rotation
and pruning live in the writer module.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from enum import StrEnum

from mcp_relay.types import JsonObject

from provgate.canonical import canonical_bytes, sha256_hex

GENESIS = "0" * 64


class AuditKind(StrEnum):
    CONFIG_LOAD = "config_load"
    PIN = "pin"
    DECISION = "decision"
    APPROVAL = "approval"
    CONTEXT_RESET = "context_reset"
    DECLASSIFY = "declassify"
    """A mode A call reached a recipient the user named (ADR 0063)."""
    OUTCOME = "outcome"
    """What a client was told about a forwarded call whose server had not answered."""
    CHECKPOINT = "checkpoint"
    """Written when a prefix is pruned; ``body.head_hash`` anchors the remaining log."""


@dataclass(frozen=True, slots=True)
class AuditRecord:
    seq: int
    ts_ms: int
    kind: AuditKind
    body: JsonObject
    prev_hash: str
    hash: str
    writer: str | None = None
    """The process that wrote the record (ADR 0082); None in logs of older versions."""

    def unsealed(self) -> JsonObject:
        fields: JsonObject = {
            "seq": self.seq,
            "ts_ms": self.ts_ms,
            "kind": self.kind.value,
            "body": self.body,
            "prev_hash": self.prev_hash,
        }
        return fields if self.writer is None else {**fields, "writer": self.writer}

    def to_json(self) -> JsonObject:
        return {**self.unsealed(), "hash": self.hash}

    def to_line(self) -> str:
        return json.dumps(self.to_json(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @staticmethod
    def from_json(data: JsonObject) -> AuditRecord:
        seq, ts_ms, kind, body = data["seq"], data["ts_ms"], data["kind"], data["body"]
        prev_hash, digest = data["prev_hash"], data["hash"]
        if not (isinstance(seq, int) and isinstance(ts_ms, int) and isinstance(kind, str)):
            raise ValueError("bad audit record header")
        if not (isinstance(body, dict) and isinstance(prev_hash, str) and isinstance(digest, str)):
            raise ValueError("bad audit record body")
        writer = data.get("writer")
        if not isinstance(writer, str | None) or (writer is None and "writer" in data):
            raise ValueError("bad audit record writer")
        return AuditRecord(seq, ts_ms, AuditKind(kind), body, prev_hash, digest, writer)


def chain_hash(unsealed: JsonObject, prev_hash: str) -> str:
    return sha256_hex(canonical_bytes(unsealed) + prev_hash.encode("ascii"))


def seal(  # noqa: PLR0917 - the fields of a record, in their order
    seq: int,
    ts_ms: int,
    kind: AuditKind,
    body: JsonObject,
    prev_hash: str,
    writer: str | None = None,
) -> AuditRecord:
    draft = AuditRecord(seq, ts_ms, kind, body, prev_hash, "", writer)
    return replace(draft, hash=chain_hash(draft.unsealed(), prev_hash))


def earliest_invalid(records: list[AuditRecord], anchor: str = GENESIS) -> int | None:
    """Index of the earliest record that breaks the chain, or None if all verify."""
    prev = anchor
    for index, record in enumerate(records):
        if record.prev_hash != prev or chain_hash(record.unsealed(), prev) != record.hash:
            return index
        prev = record.hash
    return None
