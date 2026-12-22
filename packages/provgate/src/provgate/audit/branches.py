"""Several hash chains in one audit log.

Responsibility: tell a log that is several whole chains, which part from one
another at records they share, from a log with a changed or missing record.
Two gateways of a version before ADR 0082 leave the former when they write at
the same time. It must not call either harmless: whoever can write the files
can add such a chain.
"""

from __future__ import annotations

from collections.abc import Iterable

from provgate.audit.record import GENESIS, AuditKind, AuditRecord, chain_hash


def branches(records: Iterable[AuditRecord], heads: set[str]) -> int | None:
    """How many chains ``records`` form, when that is all that is wrong with them.

    None unless every record matches its own hash and directly follows an earlier one,
    none is there twice, the earliest one is anchored, ``heads`` are among them, and
    where chains part at least one goes on without ``writer``: two processes of this
    version never part.
    """
    seqs: dict[str, int] = {}
    """Of every record so far, and of what the earliest one follows."""
    followers: dict[str, list[bool]] = {}
    """For each of these, whether the records that follow it name their writer."""
    anchor, anchors = GENESIS, {GENESIS}
    for record in records:
        if not seqs:
            anchor = record.prev_hash
            seqs[anchor] = record.seq - 1
        if record.hash in seqs or seqs.get(record.prev_hash) != record.seq - 1:
            return None
        if chain_hash(record.unsealed(), record.prev_hash) != record.hash:
            return None
        seqs[record.hash] = record.seq
        followers.setdefault(record.prev_hash, []).append(record.writer is not None)
        pruned = record.body.get("head_hash")
        if record.kind == AuditKind.CHECKPOINT and isinstance(pruned, str):
            anchors.add(pruned)
    partings = [named for named in followers.values() if len(named) > 1]
    if anchor not in anchors or not heads <= seqs.keys() or not any(not all(p) for p in partings):
        return None
    return 1 + sum(len(named) - 1 for named in partings)
