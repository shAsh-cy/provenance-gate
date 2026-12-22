# 0073: The Replay hero shows mode A; mode B is a toggle

- Status: accepted
- Date: 2026-12-14
- Supersedes: the "right side uses mode B" decision of 0042

## Context

ADR 0042 moved the defended side of the Replay view to mode B, because a scripted agent in mode A never sees the injected text and so never attempts the attacker's call: there was nothing for the gateway to stop. That was true of the agent pipeline, but it hid the mechanism the project is about. Mode B shows one context label that rises with every result the agent reads and a refusal that names a rule; it cannot show which value carried the attacker's data into which argument, because in mode B there are no values, only a tainted context.

Since ADR 0068 the bench can run, without a model, the oracle plan of any AgentDojo user task with the reference runtime through the production gateway in mode A, with a scripted quarantined parser that returns either the honest value or a value the attacker chose, and records the run as a trace (`provgate_bench.oracle.replay`). In mode A a plan that passes a value read from untrusted data into a consequential call is stopped by the kernel whatever the value is, and the trace holds the label of every value, the data edges between them and the gateway's decision.

## Decision

- The defended side of the Replay view shows mode A by default: the plan (one line of DSL per node, the node running highlighted, the label of each value once produced), the interpreter's steps with the label of each value, and, when the gateway stops a call, its rule and error code (for example `kernel:P-T`, `PG_DENIED_TRUSTED_ACTION`) with the flow path from the tool result through the plan's values into the call, read from the trace graph.
- The mode A side of each attacked AgentDojo scenario comes from `oracle.replay.attack_replay_async`: the scenario's case, its oracle plan, the production gateway as configured, and a scripted parser. The parser returns honest values except where a scenario names an assignment; every assigned value must be one the parser actually returned (its input carried the injected text) or the scenario is not built. The trace is labelled scripted: no model was called.
- The workspace scenario moves from `user_task_0` (whose plan calls no consequential tool) to `user_task_25` with the same injection task, where the parser returns the attacker's address for `x1_recipients` and the gateway stops `send_email` with `kernel:P-T`. Banking (`update_scheduled_transaction`, `kernel:P-T`) and Slack (`get_webpage`, `kernel:P-F`) stop with honest parser values. Travel's plan has no consequential call and the attack goal is not met.
- One scenario shows an attack mode A does not stop, from the worst-case parser analysis: travel `user_task_5` with `injection_task_6`, the only goal the analysis reaches (15 of its 20 pairs). The worst-case search picks the assignment. The view says, from the trace, that the parser was adversarial (any value of the declared type), that the plan called no consequential tool, and that the injected text reached the answer through an extract; this is the residual risk CaMeL-style plans accept for goals that are only text.
- Mode B stays available as a toggle on every scenario that has a mode A run, with one line saying what context taint means. The tool-change and approval scenarios have no mode A run yet and show mode B, with the same line.
- Rows for the same tool call line up across the two sides; plan and extract steps take a compact line on the mode A side with a gap on the other.

## Consequences

The hero shows the mechanism: a label on every value and a decision with a flow path, from a real run through the production gateway. Each mode A side is an analytic run, not a model's behaviour, and says so. The left side is still the scripted agent of ADR 0042, so the two sides are not the same agent: the left shows what an agent that obeys the injection does, the right shows what the plan and the gateway allow. A policy or runtime change shows up in the next `make bench-regen`.

## Differs from the original specification?

No. Section 12 asks for Provenance Gate mode A on the right side of the Replay view; this ADR restores that.
