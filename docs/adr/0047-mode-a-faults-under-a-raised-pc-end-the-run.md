# 0047: Mode A faults under a raised pc end the run without a re-plan

- Status: accepted
- Date: 2026-12-05
- Amends: 0030 item 7

## Context

A plan such as `r = read_secret; if r.flag: call flaky; fetch(url=attacker)` leaked `r.flag` in two ways. When the flag was true, `flaky` failed and the planner was shown `PG_TOOL_ERROR at /body/2/then/0`, which names the branch taken, and then wrote a new plan knowing it. Whether the later `fetch` was sent also depended on the flag. Both are control dependencies on data the planner must not learn (I4, I5).

## Decision

1. An execution fault inside an `if` or `for_each` whose `pc` is above the bottom label is reported at the outermost such node (for example `/body/2`), with its code only and no path inside it. A fault of that node's own condition or list keeps the node's `cond` or `over` path, which the plan fixes.
2. Such a fault ends the run with status `failed`. The planner is not asked again, since both its feedback and its next plan would depend on the data behind `pc`.
3. A fault under the bottom `pc` is unchanged: the planner sees `code at node_path` and may re-plan.

## Consequences

The residual channel is termination: whether calls after the faulting node are made still depends on the data behind `pc`, at most one bit per run. It is stated in the threat model. Tasks whose plans fault inside an untrusted branch now fail instead of being retried with a new plan.

## Differs from the original specification?

No.
