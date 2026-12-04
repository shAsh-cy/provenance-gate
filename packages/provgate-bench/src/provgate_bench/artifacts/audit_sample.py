"""Build ``audit-sample.json``: a short, valid audit chain for in-browser verification.

Responsibility: a deterministic chain of 30 records sealed with
``provgate.audit.record.seal`` from the genesis anchor, covering every record
kind, with bodies made only of strings, integers, booleans and nested objects
(no floats, so every JSON implementation hashes the same bytes). It must not
use the clock or a random source.
"""

from __future__ import annotations

from provgate.audit.record import GENESIS, AuditKind, AuditRecord, seal
from provgate.canonical import JsonObject, JsonValue

BASE_TS_MS = 1_796_000_000_000
RECORDS = 30
HASH_RULE = (
    "hash = SHA-256(canonical_json(record without hash) || prev_hash); canonical JSON has "
    "sorted keys, no whitespace, UTF-8; prev_hash of the record at seq 0 is the anchor"
)
_TOOLS = ("read_inbox", "send_email", "get_balance", "send_money", "search_files")


def _body(seq: int) -> tuple[AuditKind, JsonObject]:
    if seq == 0:
        return AuditKind.CONFIG_LOAD, {"policy": "default", "version": 1, "strict": True}
    if seq == 1:
        return AuditKind.PIN, {"server": "workspace", "tools": 5, "identity": {"ok": True}}
    if seq % 11 == 0:
        return AuditKind.CONTEXT_RESET, {"context": f"ctx-{seq % 4}", "reason": "user"}
    if seq % 7 == 0:
        return AuditKind.APPROVAL, {
            "approval_id": f"ap-{seq:03d}",
            "status": "approved" if seq % 2 else "denied",
            "context": f"ctx-{seq % 4}",
        }
    tool = _TOOLS[seq % len(_TOOLS)]
    allowed = tool not in ("send_email", "send_money") or seq % 3 == 0
    return AuditKind.DECISION, {
        "context": f"ctx-{seq % 4}",
        "tool": tool,
        "allowed": allowed,
        "rule": "kernel:P-T" if allowed else "kernel:P-F",
        "label": {"integrity": "trusted" if allowed else "untrusted", "readers": seq % 3},
    }


def sample_chain() -> list[AuditRecord]:
    records: list[AuditRecord] = []
    prev = GENESIS
    for seq in range(RECORDS - 1):
        kind, body = _body(seq)
        record = seal(seq, BASE_TS_MS + seq * 1500, kind, body, prev)
        records.append(record)
        prev = record.hash
    checkpoint: JsonObject = {"head_hash": prev, "records": RECORDS - 1}
    records.append(
        seal(RECORDS - 1, BASE_TS_MS + RECORDS * 1500, AuditKind.CHECKPOINT, checkpoint, prev)
    )
    return records


def audit_sample_document() -> JsonObject:
    records: list[JsonValue] = [r.to_json() for r in sample_chain()]
    return {
        "schema": "provgate.audit-sample/1",
        "anchor": GENESIS,
        "hash_rule": HASH_RULE,
        "records": records,
    }
