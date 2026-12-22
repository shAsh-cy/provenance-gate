# 0057: The main-branch gate is resumable, stamped per commit

- Status: accepted
- Date: 2026-12-14

## Context

`make full` has never passed in a fresh clone on one commit. It was one make invocation over ten targets, so every interruption started it again from `check`. Run 1 failed in `test-full` on a real bug (ADR 0056). Run 2 lost mutant patch 09 to code drift after 2 hours of earlier stages. Run 3 was stopped by the host for low memory during `test-full`, which took 87 minutes in run 2, after `check` had passed. On this laptop (6 cores, 11 GB, shared with other projects) a single uninterrupted session of more than two hours is the exception.

## Decision

`make full` runs `scripts/gate.py`, which holds the stages as a list of stage name to make targets: `check`, `test-full`, `e2e`, `audit-crash`, `mutants`, `perf`, `lighthouse`, `replay` (`bench-replay`), `soak-short` (60 s, ADR 0011) and `audits` (`pip-audit`, `npm-audit`). A new stage, such as `oracle`, is one line in that list and one make target.

When a stage passes, the driver writes `.gate/<full commit SHA>/<stage>.ok` with the command, its duration and the tool versions (Python, uv, Node, npm, Hypothesis, pytest, mcp, fastmcp, cedarpy, agentdojo). `make full` skips a stage whose stamp for HEAD exists and runs the rest. A stage always runs, and no stamp is written, when the working tree is dirty (`git status --porcelain` lists anything outside `.gate/` and the four tracked files that stages rewrite with their measurements: `mutants/results.json`, `mutants/RESULTS.md`, `web/public/data/perf.json`, `web/lighthouse/summary.json`) or when HEAD moved while the stage ran. `make gate-status` lists the stages done for HEAD and exits non-zero unless every stage has a stamp for that commit. `make full STAGE=<name>` runs one stage. `.gate/` is not tracked.

`make check-fast` now also runs `git apply --check` on every mutant patch against the working tree, so a commit that breaks a patch fails before it is made, not two hours into `make full`.

The same checks run on the same commit as before; only the session boundary moves. A stage passed in one session counts in the next only if HEAD is the same commit and the tree has no other changes.

## Consequences

- A host stop or a failure costs the stage it happened in, not the stages before it.
- A stamp is a local record, not evidence anyone else can check. The STATUS gate table names the commit and the stage durations from the stamps.
- The four measurement files are excluded from dirty detection, so a perf run rewriting `web/public/data/perf.json` does not void the stages after it. That file is also web build input, so `lighthouse` can build with a perf.json newer than the commit's. Committing the measurements afterwards makes a new commit with no stamps; the gate certifies the commit it ran on.
- Stage selection, stamp paths and dirty detection are pure functions tested in `scripts/tests/test_gate.py`, which `make check-fast` runs.

## Amended 2026-12-22: stages on GitHub's runners

The stages take longer together than the 120 minutes of one job: `test-full` and `mutants` alone took about 108 minutes on the loaded build machine. The workflow therefore runs one job per stage, and the job `check` counts as the stage of that name.

A shared runner cannot give latency numbers that may be published, and the perf stage refuses a busy one. The stage does not run there. A job of its own runs `make perf-check`, one short pass that shows only that the benchmark can measure everything it reports, and may fail without failing the workflow. The other jobs pass `NOT_HERE=perf`, and the gate then prints `not run here` for that stage. It writes no stamp and calls the gate incomplete. Without `NOT_HERE`, as on the build machine, perf is required, and `make gate-status` never accepts a gate without it.

## Differs from the original specification?

No. Section 16 lists what `make full` runs; all of it still runs on one commit.
