# 0071: The decision cache is keyed by recipient class, not recipient value

- Status: accepted
- Date: 2026-12-14
- Amends: 0013, 0063

## Context

ADR 0013 put the sorted recipients in the decision cache key, and ADR 0063 added the endorsed recipients. Both are values taken from call arguments: an e-mail address, a channel, a URL host. In steady traffic most calls name an address the cache has not seen, so the key is new on most calls although the labels repeat. On the steady workload of `provgate_bench.integration.perf_micro` (5,000 mode A decisions for a consequential mail `send` tool; 80% of calls to one of 2,000 external addresses, 20% to one of two team addresses; five distinct body labels, two `to` labels, two control labels; about half of the recipients endorsed as typed by the user; seed 20261214) the old key hit on 24.3% of decisions.

What P-F needs from a recipient `r` is not its name. For each input `i` (each argument label and the control label) it asks whether `label(i).readable_by(r)`, and, in mode A, whether `r` is endorsed (ADR 0063: then `r` also reads the `public` and `user` inputs). Two recipients with the same answers are interchangeable for P-T, for P-F's verdict, and for Cedar as long as no operator policy reads `context.recipients`.

## Decision

The cache key is `(server, tool, sink fields, the distinct (path, label) argument pairs in a canonical order, the control label, the set of recipient classes, principal, V)`, where:

- the class of recipient `r` is `(tuple(label(i).readable_by(r) for each input i in key order), r in endorsed)`; whether the call has any recipient at all is kept, since an empty set of classes differs from any other (open-world sinks depend on it);
- `V` is empty, unless an operator policy mentions `recipients` anywhere in its text, in which case `V` is the set of recipient values (`cache_key_with_recipients`). The check is made once at load (`LoadedPolicies.reads_recipients`); it is conservative (any mention counts). An operator policy that is not a `CedarLayer` is assumed to read recipients;
- a P-F denial is never cached: its explanation names the recipients that may not read, which the class does not hold. It is evaluated on every call (the kernel only; Cedar is not reached). Allowed decisions, P-T denials and Cedar decisions are cached.

"Recipient class" is defined for P-F as above and nothing else: two recipients are in the same class exactly when every input's readers include both or neither and both or neither is endorsed. Readers `ANY` on `public` data include every recipient, readers `ANY` on `user` or `secret` data include none (ADR 0049), and the unparsed recipient is included only by `ANY` on `public` data; `readable_by` already encodes all three.

## Evidence

`packages/provgate/tests/test_policy_cache_key.py`:

- for random batches of requests that share a shape (spec, argument paths) and differ in recipients (drawn from seven names, more than any reader set names), endorsed subsets and one redrawn label, any two requests with equal keys get the same `(allowed, rule, code)` from the uncached engine, and the same full decision whenever it is not a P-F denial (modes A and B);
- a cached engine of capacity 4 returns exactly the uncached engine's decision over the same random sequences, forwards and backwards;
- names no label names share a key; readers and endorsement separate keys; a P-F denial is not cached and names the right recipient; a Cedar policy that forbids one recipient by name puts values back in the key and denies that recipient after another recipient of the same class was allowed.

The existing transparency properties (`test_policy_properties.py`) and mutant 11 (key without readers) are unchanged.

## Consequences

- On the steady workload the hit rate goes from 24.3% to 84.6%. Median decision time over the 5,000 decisions, three passes each, measured at a 1-minute load average of 33.5 on 6 CPUs: 99.4 to 129.1 microseconds with the old key, 8.65 to 9.0 microseconds with this key. These were taken on a busy shared machine and are not the published numbers; `make perf` reports `policy_steady_p50_us` and `policy_steady_hit_percent` with its own load. The remaining misses are cold keys and P-F denials.
- The key costs a few more microseconds to build: one `readable_by` per recipient and input.
- An operator who writes a Cedar rule on `context.recipients` gets per-value keys and the lower hit rate back, which is correct for such a rule.
- In mode B the endorsement bit is always false in practice (the gateway never computes endorsement there), so it adds no keys.

## Differs from the original specification?

Section 3.3 keys the cache by `(tool_id, arg_labels, pc_or_context_label, principal)`. ADR 0013 added recipients by value because that key is unsound for P-F; this ADR keeps it sound while keying recipients by what P-F reads from them.
