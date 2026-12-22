# 0082: Several gateways write one audit log

- Status: accepted
- Date: 2026-12-22

## Context

Two windows of one MCP client start two stdio gateways on one state directory. Each read the newest record of the audit log when it started and then chained its own records from its own last one, so the two chains were mixed in one file. Every record was there, and `provgate audit verify` said that the hash chain was broken, as it does after a manipulation. A log that accuses its user of tampering in normal use proves nothing. Refusing the second window is no answer, because nothing tells the user why their second window has no tools.

## Decision

- There is one chain, written in turns. A batch (ADR 0016, 0062) is written under a file lock on `audit/lock`: take over what the other processes wrote, number and chain the batch from the newest record, append, fsync, replace `head.json`, rotate and prune, unlock. Opening the log, which cuts off a torn last line, takes the same lock. The sequence number is therefore given when a record is written and no longer in `append`. The time is still that of `append`, so the times of two processes can be out of order by about one batch.
- Each record has a new field `writer`: the process id and a random part that is chosen at each start. The hash covers it. Records without it verify as before.
- The kernel frees the lock when a process dies. The next one cuts off a line that was left half written, goes on behind records that were written but not yet anchored, and fsyncs them before it opens another segment. A write that fails halfway, as on a full disk, removes its own torn line before it unlocks; only that process's log has failed (ADR 0062), and the others go on if they can.
- The holder of the lock marks the lock file when it takes it and after every write. A process gives up only when the mark stays the same for 30 seconds, for example because another gateway was suspended in the middle of a batch. Its log has then failed, so it forwards nothing more. Waiting for many busy processes is not an error.
- Following the newest record on disk must not hide a change that was made while a gateway runs. A gateway follows it only if both of these hold. Otherwise it writes one line to its log, its next record breaks the chain, and `audit verify` fails from then on.
  - Its own last record is where it was. If the segment is gone, `head.json` must prove that a gateway pruned it: next to the newest record it names, and signs, the newest record ever pruned, and that must be the own last record or a later one.
  - The newest record on disk is signed. Either `head.json` names it, or the intent does. The intent is a line in the lock file that a gateway writes and signs before each write: the record that the new ones follow, and the last new one. After the write it names the last one twice. It covers a gateway that is killed after its records and before `head.json`. If the kill cut the write short, the records between these two are accepted, as a restart accepts them, if `head.json` is genuine, because a kill does not damage it. An intent that follows a record newer than the log holds shows that records were removed, also when an old `head.json` was put back.
- `audit verify` and `audit tail` take the lock only to open the segments, note their sizes and read `head.json`. They then read up to these sizes, so a long verification stops nobody, and a segment pruned meanwhile can still be read. They create no file.
- For a log that is already broken, `audit verify` checks whether every record is whole and directly follows an earlier one, whether the anchored record is there, and whether the chains part only where a record without `writer` goes on. It then says that this is what two gateways of an older version leave. It still fails. The chain has no key, so somebody who can write the files can add such a chain, or cut the end off the one that `head.json` does not name; the text says that the log cannot prove otherwise. After any other change the reason stays the one it was.

## Alternatives

- One log per process, with an order between them. Every reader, the anchor, `--expected-head` and pruning would need to know all of them, and a deleted log of a process that has ended would have to be noticed.
- One process that writes for all. It would need a channel, an election, and an answer for records on the way when it dies.

## Consequences

- A gateway of an older version on the same state directory neither takes the lock nor follows the others. Every record is still written, but the log then fails with the text above, or with the usual one if the older gateway starts in the middle of a write and cuts off a line. Stop every gateway before the upgrade.
- An older version reports a log of this version as broken, because it leaves the `writer` field out of the hash.
- Waiting for the lock happens on the writer thread. A signal waits for it too: with a process that floods the log, closing takes as long as the batches before it.
- `fsync_interval_ms` below 10 now counts as 10, because a process that writes without a pause keeps the lock from the others.
- Not covered: somebody who puts back an old state of the whole directory, with the head and the lock file of that time, when no running gateway wrote anything since. An old `head.json` with the lock file deleted or blanked is enough, because without the intent nothing contradicts the old head. If one is started on a shortened log, a prune by it can reach past the last record of a gateway that was idle all the while; that one then follows. `--expected-head` finds both. A cut-off last line without a newline is removed as the rest of an interrupted write, whoever wrote it.
- If `head.json` is removed or damaged and the last record of an idle gateway was pruned meanwhile, nothing proves the prune, and that gateway breaks the chain.
- A network file system without working `flock` is not covered.
- Cost for one process, measured on the loaded build machine (load above 20; three runs each before and after): `append` takes 11 to 12 microseconds at p50 in both. A batch needs about 0.25 ms more of the writer thread, 0.56 ms before and 0.80 ms after without the fsyncs; with them it takes 33 to 63 ms before and 37 to 57 ms after, so the difference is inside the spread. A record is about 30 bytes longer. The signed intent adds about 0.2 ms to a batch.

`tests/test_audit_shared.py` checks random orders of three writers with rotation, pruning, crashes, torn lines and an anchor that is behind; 20 rounds of four real processes of which two are killed; a process killed with the lock in the middle of a line; one that keeps the lock; a write that stops halfway; verification while the log is pruned; records removed while gateways run; and logs of older versions, whole, with two chains, and changed.

`tests/test_e2e_two_gateways.py` starts two real gateways and compares every answer with the log. The same comparison was run by hand with floods of calls to real gateways that were ended by signals, by the end of their input and with SIGKILL: 25 rounds of three gateways, 20 of two that were always killed, 5 of six, and 20 of one. Of 196,568 answers no decision was missing for a gateway that ended in any way but SIGKILL, every log verified, and no verification failed while the gateways wrote. SIGKILL lost 290 decisions, those of the last batch, as before.

`tests/test_audit_changed.py` changes the log in 36 ways, each with one gateway, with another that has ended or still runs, and with another that pruned the own last record, and checks that the log no longer verifies after the next record of each.

This amends ADR 0016, 0051 and 0062, which speak of one writer.

## Differs from the original specification?

No.
