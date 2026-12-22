# 0077: Decisions and traces report every stage of the gate

- Status: accepted
- Date: 2026-12-21

## Context

The interface draws the gate as a stack of stages and shows where a call stopped. A decision named only the rule that decided, so the page would have had to guess what the other stages did.

## Decision

A decision event and a trace call step may carry `stages`: seven entries, in the order the code runs them.

| Stage | Code |
|---|---|
| `pin` | `PinGate.on_call` |
| `label` | labels for the call, `ControlLabels.labels_for` |
| `trusted_action` | `check_trusted_action` (P-T) |
| `permitted_flow` | `check_permitted_flow` (P-F) |
| `operator_rules` | `CedarLayer` |
| `audit` | `Recorder.decision` |
| `server` | the upstream call |

Each entry has an outcome: `passed`, `refused`, `approved` (an approval stood in for the check) or `not_reached`. A refused call is still written to the audit log, so `audit` is `passed` on a refusal while `server` is `not_reached`.

Two outcomes are easy to read as more than they say:

- `audit: passed` means that the decision record was accepted by the audit log, which queues it in order and writes it in the background. It does not say that the record is on disk yet. If the log cannot accept it, the call fails and no decision event is sent, so `audit` is never `refused`. If a later write fails, the log refuses every record after it (ADR 0062).
- `server: passed` means that every check let the call through and the gateway goes on to forward it. The event is sent before the server answers, so it does not say that the server received the call, that the tool succeeded or that its result was accepted.

`content_args` holds plain argument names, such as `body`. A stage's `inputs` holds the same strings as the `source` of the decision's flow path, such as `arg $['body']` or `pc`, so a page can match a stage to the path. The two are not interchangeable.

`us` is the measured time in the live event. Scenario files are regenerated and compared byte for byte, so their `us` is null and the page shows the stage's published median from `perf.json` instead, saying so.

A trace also carries the role and label of each argument, and the changes between the starting and final environment of the run. A scenario carries a verdict for the attack and for the task, taken from AgentDojo's own checks.

All fields are optional additions, so the event schema version stays 1.

## Consequences

- Stage reports are built from the decision that was made, never by deciding again.
- The timing added to the hot path is measured by `make perf` like any other cost.

## Differs from the original specification?

No.
