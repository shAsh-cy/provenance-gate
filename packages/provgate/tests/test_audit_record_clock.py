"""Audit record chaining and clocks."""

import json

import pytest
from provgate.audit.record import (
    GENESIS,
    AuditKind,
    AuditRecord,
    chain_hash,
    earliest_invalid,
    seal,
)
from provgate.clock import ManualClock, SystemClock


def _chain(n: int) -> list[AuditRecord]:
    out, prev = [], GENESIS
    for i in range(n):
        rec = seal(i, 1000 + i, AuditKind.DECISION, {"i": i}, prev)
        out.append(rec)
        prev = rec.hash
    return out


def test_chain_verifies_and_detects_tamper() -> None:
    recs = _chain(5)
    assert earliest_invalid(recs) is None
    tampered = AuditRecord(
        2, recs[2].ts_ms, recs[2].kind, {"i": 99}, recs[2].prev_hash, recs[2].hash
    )
    assert earliest_invalid([*recs[:2], tampered, *recs[3:]]) == 2
    assert earliest_invalid(recs[1:]) == 0
    assert earliest_invalid(recs[1:], anchor=recs[0].hash) is None


def test_hash_covers_prev_hash() -> None:
    rec = _chain(1)[0]
    assert chain_hash(rec.unsealed(), GENESIS) == rec.hash
    assert chain_hash(rec.unsealed(), "f" * 64) != rec.hash


def test_round_trip_json() -> None:
    rec = _chain(1)[0]
    assert AuditRecord.from_json(json.loads(rec.to_line())) == rec
    with pytest.raises(ValueError, match="header"):
        AuditRecord.from_json({**rec.to_json(), "seq": "x"})
    with pytest.raises(ValueError, match="body"):
        AuditRecord.from_json({**rec.to_json(), "body": []})


def test_clocks() -> None:
    c = ManualClock()
    t0, m0 = c.now(), c.monotonic()
    c.advance(2.5)
    assert (c.now() - t0, c.monotonic() - m0) == (2.5, 2.5)
    with pytest.raises(ValueError, match="backwards"):
        c.advance(-1)
    s = SystemClock()
    assert s.now() > 0
    assert s.monotonic() >= 0
