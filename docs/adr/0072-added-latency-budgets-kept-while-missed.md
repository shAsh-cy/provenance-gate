# 0072: The added-latency budgets are kept while the measurement misses them

- Status: accepted
- Date: 2026-12-14
- Relates to: 0070, 0071

## Context

Section 10 proposes an added p50 of at most 0.5 ms and an added p99 of at most 2 ms for results up to 64 KB, on stdio and on Streamable HTTP. With the floor now the relay with an empty interceptor chain (ADR 0070), a short `make perf`-equivalent run (`--runs 1 --calls 300 --warmup 30`, output to a scratch file, not published) reported every one of the four as missed:

| budget | target | measured | load1 before / after |
|---|---|---|---|
| added p50 over the stdio floor | 500 us | 7046.2 us | 44.95 / 32.65 |
| added p99 over the stdio floor | 2000 us | 48118.3 us | 44.95 / 32.65 |
| added p50 over the http floor | 500 us | 7116.5 us | 44.95 / 32.65 |
| added p99 over the http floor | 2000 us | 4770.2 us | 44.95 / 32.65 |

The machine has 6 CPUs, so a load average of 33 to 45 means about six runnable threads per CPU. The quiet guard refused the run. At that load the wall-clock differences are noise: in the same run the 16 KB HTTP payload had an added p50 of -172.1 us, and three interleaved stdio rounds of 2,000 calls each (load 22 to 39) gave a floor p50 of 7.4 to 18.1 ms and a gateway p50 of 10.3 to 17.4 ms, with the gateway faster than the floor in some rounds.

CPU time is less sensitive to load than wall time, and it says the p50 budget is tight on its own terms. `bench/perf/attribute_stdio.py`, 1 KB results, after the change in ADR 0071 and the single forwarded call in the policy stage:

| cause | us per call | how measured | n, load1 |
|---|---|---|---|
| gateway child CPU minus floor child CPU (all threads) | 686.6 (3333.3 - 2646.7) | `/proc/<pid>/stat` across the measured calls, median of 3 rounds | 1,500 calls per round, 27.6 to 30.4 |
| of which system time (pipe writes, audit write and fsync, thread wakeups) | 126.7 (426.7 - 300.0) | the same, system field only | as above |
| interceptor chain: pin gate, policy, labelling, redaction | 203.0 (min 121.0) | main-thread CPU, median of 15 batches of 200, stub upstream | 3,000, 23.3 |
| audit writer thread | 69.5 (min 55.4) | writer-thread CPU per call | 3,000, 23.3 |
| larger response line (1,550 bytes against 1,137): SDK dump and client parse | 21.9 (8.2 + 13.7) | main-thread CPU, gateway minus floor | 3,000, 23.3 |
| not attributed: thread handoffs, GIL contention with the writer thread, cache effects under load | about 265 | the remainder | |

The interceptor chain alone is below 0.5 ms. The whole per-call CPU difference exceeds it by about 190 us at the measured load, and CPU per call rises with load, so the figure on a quiet machine may be lower.

## Decision

Keep all four budgets as section 10 states them. Do not revise them from numbers taken on a loaded machine. The `make perf` run on a quiet machine (the guard passing before and after) decides whether they are met; this ADR records what was measured until then.

## Consequences

- `perf.json` keeps reporting the four budgets with `met: false` and the measured value for as long as they are missed; the budget rows link this ADR.
- The next work on the stdio added p50, in order of measured size: the not-attributed 265 us (profile the gateway child with the writer thread present, on a quiet machine), the policy stage (control labels, call hash and decision record are about 55 us of its 127 us), and the audit writer's per-call flush (about 70 us of CPU plus most of the 127 us of system time).
- If the quiet run still misses a budget, a later ADR states the revised budget and why, as section 10 requires.

## Differs from the original specification?

No. It records a missed budget, as section 10 asks, and does not change it.
