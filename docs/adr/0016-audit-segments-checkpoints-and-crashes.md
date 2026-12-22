# 0016: Audit segments end with the checkpoint; a torn final line is a crash

- Status: accepted
- Date: 2026-12-04

## Context

The audit log must stay verifiable after rotation, pruning and a crash at any point, and a crash may lose at most the last `fsync_interval_ms` of records. Pruning deletes the oldest segments, so the earliest remaining record no longer chains from GENESIS; a checkpoint record carries the head hash of the pruned prefix. If the checkpoint sits in the segment still open for writing, a torn write could remove it and leave the remaining log unanchored.

## Decision

- Writes append whole lines. Before a line would push a segment past `segment_bytes`, the writer fsyncs and rolls to a new segment, so a segment exceeds the limit only when one record is larger than it.
- After each batch, if more than `keep_segments` segments exist (at least 2 are kept) or the oldest closed segments' newest record is older than `keep_days`, the writer appends a checkpoint record (`head_hash`, `head_seq`, `pruned` file names) as the last record of the current segment, fsyncs it, rolls to a new segment, and only then deletes the pruned files. A checkpoint is therefore always in a closed segment and on disk before anything is deleted.
- `verify_dir` treats bytes after the last newline of the last segment as the remains of an interrupted write and ignores them (`torn_tail`). Such bytes in any other segment are an error. The earliest record must chain from GENESIS or from the `head_hash` of a checkpoint present in the log.
- On start, `AuditLog` truncates a torn tail and continues the chain from the last complete record.

## Consequences

A segment holding a checkpoint is usually shorter than `segment_bytes`. Retention counts the open segment, so `keep_segments: 2` keeps the newest closed segment plus the open one. Records queued but not fsynced at a crash are lost, which is the documented window. A property test interleaves writes, rotations, prunes, clock jumps and crashes that truncate the last segment at a random byte; a subprocess test kills a writer with SIGKILL while it writes.

## Differs from the original specification?

No.
