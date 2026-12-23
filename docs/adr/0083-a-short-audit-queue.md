# 0083: At most 1,024 audit records wait for the disk

- Status: accepted
- Date: 2026-12-23

## Context

`AuditLog.append` queues a record and returns; a writer thread hashes, writes and fsyncs the queue in batches (ADR 0062). When 65,536 records wait, `append` writes them itself before it returns, so the caller waits for the disk (back-pressure).

That limit was so high that it hardly ever acted. When calls came faster than the disk took their records, the queue held tens of thousands of them and the process grew, up to 478 MB on GitHub's machine at 3,085 calls a second. Python gives little of that back. The 60-second soak of `make full` therefore failed there, and on the build machine next to other work.

## Decision

`MAX_QUEUE` is 1,024. Nothing else changes: the record that fills the queue is written, with all before it, before `append` returns, and the caller waits that long.

The number is not tuned. It is far above what waits in normal use, where a batch is written every 50 ms (1,024 records in 50 ms would be 20,000 calls a second), and small records take about 1 KB each in memory (15.3 MB for up to 12,000 in the test below), so a full queue takes about 1 MB.

## Consequences

- Memory no longer depends on how long a flood lasts. `tests/test_audit_writer.py::test_a_flood_of_records_needs_no_more_memory_than_a_short_one` appends 2,000 and then 12,000 records without a pause while the writer thread works and each fsync takes 250 ms, and allows the longer flood less than twice the peak of the short one. It needs 1.3 and 1.7 MB. With the old limit it needed 2.1 and 15.3 MB, and the test fails.
- In a flood the gateway accepts fewer calls, because they now wait for the disk instead of filling the memory. Six runs of the gateway soak in this order, with 30 seconds of calls each, on the build machine with little other work:

| Limit | Calls a second accepted in the 30 s | Time until all records were on disk | Calls a second over that time | Peak memory |
|---|---|---|---|---|
| 65,536 | 1,573 | 49.2 s | 960 | 340 MB |
| 1,024 | 898 | 30.4 s | 885 | 192 MB |
| 1,024 | 964 | 30.1 s | 962 | 192 MB |
| 65,536 | 711 | 53.9 s | 396 | 201 MB |
| 65,536 | 1,187 | 40.3 s | 884 | 276 MB |
| 1,024 | 925 | 30.3 s | 917 | 192 MB |

  On GitHub's machines the 60-second soak took 1,961 calls a second and peaked at 216 MB, against 3,085 calls a second and 478 MB in an earlier run with the old limit. Those machines differ from run to run.

  The medians of the calls accepted are 1,187 and 925 a second, 22% fewer. That is the cost for a client that sends a short flood. The old limit only put the work off: its runs needed 10 to 24 seconds more to write their records, and over the whole time the medians are 884 and 917. Three runs each, and the old limit's differ by more than a factor of two, so these are rough figures. The soak uses segments of 64 KB and keeps four, so it starts a new file far more often than the default of 16 MB does.
- `append` runs on the event loop. While it writes a full queue, the gateway answers no other call. That was so before, for a batch 64 times as large.
- A crash loses fewer records: at most the queue and the batch that is being written.
- The soak calls the gateway inside one process. Over stdio and HTTP a client that sends one call after another reaches about 500 calls a second even without the gateway, so there the queue fills only when nothing is written for about 2 seconds: the disk stops, or another gateway holds the lock of the log (ADR 0082). The gateway then answers nothing until it can write or the wait for the lock ends after 30 seconds. With the old limit it went on answering for longer, with the same end.

## Differs from the original specification?

No.
