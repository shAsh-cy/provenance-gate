# 0084: The latency budgets stay as they are after a quiet run

- Status: accepted
- Date: 2026-12-23
- Relates to: 0070, 0072, 0081

## Context

ADR 0072 left the decision about the added-latency budgets to a run on a quiet machine. That run took place on 2026-12-23 on commit `6573e9c`, and the quiet guard passed before, during and after it. Worst result size up to 64 KB, measured values rounded up:

| Budget | Target | Measured |
|---|---|---|
| added p50 over the stdio floor | 500 us | 378.1 us |
| added p99 over the stdio floor | 2,000 us | 1,331.2 us |
| added p50 over the http floor | 500 us | 539.2 us |
| added p99 over the http floor | 2,000 us | 1,859.6 us |

The third is missed. With 1 KB results each of the five runs was over 500 us (509.7 to 868.9).

## Decision

All four budgets stay. The one over HTTP counts as missed, and the README, STATUS and the website say so. A budget of 550 us would turn the result green and change nothing for a user.

## Consequences

- `make perf` passes while a budget is missed, as before: it reports the miss and fails only when a call fails or the machine was not quiet.
- The stages the gateway times account for 211 us of the 539 us. The other 328 us are not explained. Over stdio 145 us of 378 us are not. The next work on latency starts there.

## Differs from the original specification?

No. The budgets are those it proposes.
