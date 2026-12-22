# 0079: Mode B context labels survive a restart

- Status: accepted
- Date: 2026-12-22

## Context

ADR 0050 says a mode B context returns to BOTTOM only through `provgate context reset`, but the labels were held in memory. After a restart, clean or not, every context read as BOTTOM: a client that had read untrusted text and was refused could send the same mail to the attacker without approval. A server can crash the gateway or wait for an update, so this is an under-block an attacker can hope for.

Two designs were considered: treat every context that existed before the start as TOP until a reset, or save the labels. The former writes nothing for a label, but needs a durable record of which contexts existed, which is the same file, and it makes every routine restart end in a reset, which trains operators to reset without looking.

## Decision

- `state_dir/contexts/labels.json` maps each context id to its label. It is replaced atomically and fsynced (`FileStore`).
- When a result raises the label of its context, the gateway writes the new label before it returns the result. If the write fails, the result is withheld (`RELAY_INTERNAL_ERROR`). The label in memory rises at once, so other calls of the context see it, and the write runs on a thread, so other calls go on. A call that is cancelled during the write hands out no result.
- A result that the saved label covers writes nothing. A label can only rise, but its readers can shrink one name at a time, once per result. So the number of writes has a bound of its own: after 16 for one context the file gets TOP, which covers everything that can follow. The label in memory stays exact; after a restart that context is TOP.
- A server chooses the readers of its results. A label with more than 256 readers, or with a name over 320 characters, becomes TOP, in the result as in the context, so it reaches neither the file nor the events. The flow path of a refusal in that context names the server and this reason, until a restart, and the log names the server once.
- The labels are loaded at start through the bounds of ADR 0050 (live entries, tombstones, filter). TTL and LRU eviction do not touch the file, so eviction followed by a restart clears nothing. A context the filter reads as TOP is saved as TOP when it next receives a result.
- `provgate context reset` removes the entry from the file, then from memory. A result that is waiting for its label to be written at that moment reaches the client after the reset, so its label is joined again: the reset covers what the client had, not what it gets afterwards. The operator may therefore see the context tainted again at once.
- Several gateways may use the file at once, as two windows of one client on stdio do. Every change takes a lock (`contexts.lock`), reads the file again, joins the one label it is about and writes. A lock that is not free within 5 s withholds the result.
- When the file is missing although the audit directory shows that a gateway ran here, or it cannot be parsed, nobody knows which contexts had a label: every client issued at that moment, and stdio, is TOP until reset, and the log says so. The file keeps such a context as null, and a refusal in it states the reason and the exact reset command. As soon as the context receives a result above BOTTOM, the file gets TOP in place of null and the text stops: from then on the context is tainted by what it read, and the text would teach people to reset instead of looking. A malformed entry makes its own context TOP in the same way. A client issued later starts at BOTTOM, as does every client of a state directory that was never used.

Cases:

- **HTTP client.** The context is the client name (ADR 0008). A name that is removed and issued again is the same context and keeps its label: replacing a token must not launder it. Reset it when the name is given to another agent.
- **stdio.** The context is the life of the process, which ends when the client closes stdin; the entry is then removed. A gateway that ended any other way (crash, kill, Ctrl-C) leaves its entry behind. Nobody can tell which client comes back for it, so every stdio session that starts gets the labels of all sessions left behind, in a new context of its own, and the log says so with the command that clears it. The entries left behind stay on offer until a session that inherited them calls a tool and ends cleanly, or is reset; that clears what it inherited, not what another session left behind later, and not the label of another live session that inherited the same. A session that called no tool leaves them on offer: a client that only starts the gateway, lists the tools and closes it, as many do to show them, says nothing about the one that is to come back. An earlier version gave them to the next session only: with two clients killed at once, the one that had read nothing could take the label over, and the other started clean. A live session holds a lock on its context until it ends, also after a reset; the kernel frees it when the process dies, and nothing but the session itself removes its entry.
- **Mode A** keeps no context labels. What a client reads there is unknown to mode B, so a mode A gateway marks an existing file when it starts, and the next mode B gateway treats every context in the file and every client issued by then as one without a record. This holds for A to B and for B to A to B. Without a file the audit log says the same.

## Consequences

- After an upgrade to this version, the clients of a mode B gateway that has run before start at TOP and need one `provgate context reset` each (`docs/UPGRADING.md`).
- Cost on the hot path, measured on the build machine (WSL2, 6 cores, load average above 20 from other work): reading and joining a label that does not rise takes 4 to 6 microseconds at p50, the same range as before this change. A call whose result raises the label waits for one file write with two fsyncs: 41 ms at p50 with 1 saved context, 44 ms with 100, 57 ms with 1,000 (p99 95, 57 and 88 ms), on that loaded disk. Other calls go on meanwhile; two contexts that rise at once write one after the other.
- The file has one entry per context that ever held a label: the clients the operator issued, the live stdio sessions, and those left behind, of which the next session that starts makes one entry.
- One stdio session that did not end cleanly restricts every new one until a session that called a tool is closed normally, or one is reset. A client that always kills its gateway never closes normally: its sessions stay restricted until the operator resets one.
- Not covered: when a session that inherited the labels called a tool and ends cleanly, they are gone for a client that comes back only after that. That is what a clean end meant before.
- Several gateways may also share the audit log of the state directory (ADR 0082).
- A reset cannot lower a live stdio session of another process: its entry is locked, and the answer is that there is nothing to clear.
- Not covered: a mode A and a mode B gateway that run at the same time on one state directory. The mark is set when mode A starts, so what it reads after a mode B start is not known there.
- Not covered: a client that closes stdin and starts a new gateway while it keeps its conversation gets a clean context, by the definition of ADR 0008. Someone who can edit the state directory can edit the labels (the same OS user, out of scope). If the file is lost together with the record of a removed client, that name starts clean when it is issued again.

`tests/test_ledger.py` checks a model that never forgets against random sequences of results, reads, evictions, resets and crashes; damaged files; failed writes; when the reset text may appear; the bounds; processes that share the file; mode A in between; the stdio cases, with random orders of sessions that start, read, die, end and are reset; and a reset while a result waits.

## Differs from the original specification?

No.
