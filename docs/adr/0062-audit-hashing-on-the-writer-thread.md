# 0062: Hash audit records on the writer thread

- Status: accepted
- Date: 2026-12-14

## Context

`AuditLog.append` serialised each record to canonical JSON, hashed it into the chain and serialised it again as a line, all under the chain lock and on the caller's thread. The perf harness put the audit stage at about 93 us p50 per call (`docs/STATUS.md`, stdio, 1 KB). A micro-benchmark of `append` alone (`time.perf_counter_ns` around each call, 20,000 appends of a decision body shaped like the gateway's, after 200 warm-up appends, keyed log, default config, background writer running) gave a median of 42.5 to 47.1 us over three runs on the development machine.

ADR 0016 states the crash window: a crash loses at most the records not yet written and fsynced, which the writer flushes at most once per `fsync_interval_ms` (50 ms by default), and a crash never leaves an invalid chain prefix. ADR 0051 adds the keyed head anchor, rewritten by the writer thread after each flush.

## Decision

- `append` checks the kind and the body, then under the chain lock gives the record its sequence number and timestamp and queues it as a frozen record. It does no serialisation and no hashing, and returns nothing (`AuditSink.append` now returns `None`; no caller used the hash).
- The writer thread drains the queue in order under the I/O lock, then for each record computes the canonical form, chains it to the head (`hash = SHA-256(canonical(record without hash) || prev_hash)`, unchanged), serialises the line, writes the batch and fsyncs. Only that thread, or a caller of `flush`, `rotate`, `close` or `head`, which take the same I/O lock, extends the chain, so the chain order is the order of the sequence numbers, which is the enqueue order.
- Checkpoint records get their sequence number under the chain lock behind every record queued before them, and are hashed with the rest of their batch.
- `head` writes everything queued before it returns the hash, since the in-memory head no longer moves on `append`.
- The body passed to `append` belongs to the log from then on; callers build a fresh body per record (the recorder does).

## Consequences

The decision record is still queued before the call is forwarded, so its place in the chain is unchanged. A record queued but not yet hashed at a crash is lost whole, like a record hashed but not yet written was before; the window is still the records not yet fsynced: at most those queued in the last `fsync_interval_ms` plus the time to hash and write one batch. Recovery, verification and the head anchor are unchanged: the anchor is written after the batch it names is fsynced.

Measured with the same micro-benchmark after the change: median 12.2 to 12.5 us per `append` (n = 20,000, three runs), of which the recursive body check was about 9.0 us (median of 20,000 checks of the same body). The body check then walks with a stack and tests exact types before `isinstance` (6.3 us on the same body), which brought `append` to a median of 7.7 to 10.4 us (n = 20,000, five runs; the machine was shared, hence the spread). The writer thread still runs Python code, so on CPython it competes with the request path for the interpreter lock; the per-call saving appears as added work on that thread, not as free CPU. The perf harness's `audit` stage now measures the check and the enqueue only (ADR 0043 describes the older split).

`tests/test_audit_writer.py::test_crash_between_enqueue_and_hash_leaves_whole_records` stops the writer thread while it hashes a chosen record, with more records queued behind it, kills the process with SIGKILL, and checks that every record is absent or present and valid, that the chain and the anchor verify, and that a reopened log continues the chain. The existing crash tests are unchanged and pass.

## Overrides the build prompt?

Yes. Section 3.10 says the hash chain is extended synchronously in memory. It is now extended on the writer thread, in enqueue order, before the batch is written. The ordering, the crash window and the verifiability that the synchronous extension was there to give are kept.
