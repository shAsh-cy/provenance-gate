# 0051: A keyed head anchor for the audit log

- Status: accepted
- Date: 2026-12-05

## Context

The audit chain is plain SHA-256 (ADR 0016), so anyone who can write the log files can delete the newest records, or rewrite the whole log from GENESIS, and `provgate audit verify` still passes: nothing outside the chain names its head. The browser view re-verifies the chain with plain SHA-256, so the record format should not change.

## Decision

- Records keep their public SHA-256 chain. The writer also keeps `head.json` in the audit directory: the `seq` and `hash` of the newest fsynced record and an HMAC-SHA-256 of both under a key derived from the server key (`HMAC(server.key, "provgate audit head anchor v1")`). It is replaced atomically after every flush (the background thread, at most once per `fsync_interval_ms`), so `append` does no extra work.
- A new keyed log writes an anchor at GENESIS when it is created, so a writer killed before its opening flush is anchored still verifies, and a missing `head.json` means it was removed.
- When pruning, the anchor is rewritten after the checkpoint record is fsynced and before any segment is deleted, so a crash cannot leave an anchor naming a deleted record.
- `provgate audit verify` checks the chain, then requires `head.json` to exist when the log holds records, its MAC to verify, and its record to be in the chain. It prints the head as `SEQ:HASH`; `--expected-head SEQ:HASH` requires a head recorded earlier, and kept off the host, to still be in the log.

## Consequences

Detected: a change to any record at or before the anchored head; deletion of anchored records (tail truncation); a whole-log rewrite; removing or editing `head.json`; and, given `--expected-head`, a rollback of log and anchor together to an earlier state.

Not detected: loss or removal of records written after the last anchor (at most one flush window, the same window a crash loses); replay of an older `head.json` together with a log truncated to match it when no expected head is given; anything by an attacker who can read `server.key` (the same OS user, which is out of scope). Deleting the audit directory and `head.json` together is detected only with `--expected-head`. A `head.json` removed while the gateway is stopped is replaced at its next flush, so run `provgate audit verify` before restarting after an incident.

Each flush costs one extra small file write with two fsyncs on the writer thread. `tests/test_audit_writer.py` covers truncation, rewrite, forged and missing anchors, rollback with an expected head, pruning, a crash property test with torn tails, and a SIGKILL test of a keyed writer.

## Differs from the original specification?

No.
