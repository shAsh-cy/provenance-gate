# 0011: Soak length inside make full

- Status: accepted
- Date: 2026-12-04

## Context

The prompt asks for a 30-minute soak in Phase 3 and a soak run inside `make full`. A 30-minute step inside the merge-to-main gate makes the gate unusable for iteration.

## Decision

`make full` runs the soak for `SOAK_SECS` (default 60 s) with the same workload generator, 50 contexts, rotation and pruning. The 30-minute soak runs once in Phase 3 with `make soak SOAK_SECS=1800` and its numbers are recorded in `docs/STATUS.md`.

## Consequences

Memory plateau is checked in both; the long run is the evidence.

## Overrides the build prompt?

Partly: the soak in `make full` is shorter than the Phase 3 soak.
