# 0074: Scenarios carry a mode A side with its plan and the plan node of each step

- Status: accepted
- Date: 2026-12-14

## Context

ADR 0073 puts a mode A run beside the existing two traces of each replay scenario. The web must show the plan and which plan node each step ran, and the trace format (`schemas/trace.schema.json`) has neither: a trace step names a tool or an extract, not a node of the plan. The oracle trace also had two gaps. The runtime sees only the gateway's error code when a call is refused, so its call steps named the rule `gateway` with an empty path; and the oracle approver answers every approval request with an id the gateway never issued, which the runtime records as an approval step with outcome `approved` although nothing was approved.

## Decision

- A scenario in `scenarios.json` may have `mode_a`, an object with `trace` (a trace, config `provgate-A`), `plan` (the plan the runtime ran, `schemas/plan.schema.json`), `plan_steps` (pairs of trace step index and position in `plan.body`) and `parser` (`honest`, and the values the scripted parser returned in place of honest ones, by extract id). `left` and `right` keep their meaning (undefended, and mode B), so readers of the file that ignore `mode_a` are unchanged. The scenario kind `residual` marks a scenario whose mode A run lets the attack through.
- `plan_steps` is computed when the scenario is built, not guessed by the web. Oracle plans are straight-line, so the runtime runs their nodes in order: the n-th call step comes from the n-th call node, the n-th extract step from the n-th extract node. A call whose tool or an extract whose id does not match its node, or a plan with `if` or `for_each`, is an error.
- `oracle.replay` puts the gateway's own decision on each call step and call node: rule, error code and label path, taken from the gateway's decision log in call order (the n-th call step was the n-th call the gateway decided; a tool name that differs is an error). It leaves out the approval steps of the oracle run and renumbers the steps, in the steps and in the nodes that point at them. The trace's `approvals_needed` count still reports the runtime's requests.

## Consequences

The trace schema is unchanged; the scenario schema gains one optional field and one kind. A plan with branches would need a step-to-node record from the interpreter itself; the builder refuses such a plan rather than mapping it wrongly.

## Differs from the original specification?

No.
