# 0030: Mode A runtime semantics the specification left open

- Status: accepted
- Date: 2026-12-04

## Context

The original specification fixes the plan DSL, the label rules and the invariants, but leaves several runtime choices open: what a name bound to a call result refers to, how the static flow pre-check obtains labels, what a call result's label depends on, what an approval raises, and what happens after a denial. Each choice affects soundness or utility, so they are recorded here.

## Decision

1. **Call results.** A name bound to a call refers to the result's `structuredContent` when the pinned signature declares an output schema and the result carries an object there; otherwise to the text blocks of `content` joined by newlines. References with a `path` select inside that view and keep the fine-grained label of the selected node (`LabelMap.label_at`).
2. **Result labels depend on the call.** A result value is labelled with the gateway's label joined with every argument label and `pc`. A result can only be as trusted as what chose it.
3. **Static labels are lower bounds.** The flow pre-check uses the sink spec's `result` and `result_paths` labels (`LabelMap.own_at`, the nearest explicit entry), which the gateway can only restrict. A finding therefore means a violation in every run. Two approximations: a `for_each` item takes the label of its list node (an explicit, less restrictive label on one index is ignored), and recipients are known only when written as literals (a recipient that is a reference adds no P-F finding).
4. **Static flow mode.** `RuntimeConfig.static_flow="reject"` (default) fails a plan with `PLAN_STATIC_FLOW` before any call. `"ask"` runs it and sends each violating call to the approver; this mode exists to measure user burden instead of losing the task.
5. **Approvals.** (Amended by ADR 0046: the call is sent with its own labels and the approval id, and endorsed only after the gateway reports it used the approval.) An approved call is sent with every argument label and its `pc` endorsed (`Label.endorsed`), with the approval id in `_meta`. New value nodes record the approval. The result of an approved call is still joined with the unendorsed `pc` of the branch it ran in: the approval covers the call, not the control decision around it. Property test I4 found this case.
6. **Denials stop the run.** A call that is denied and not approved ends the run with status `blocked`. It is not re-planned, since a re-plan would only search for another way to perform the same denied action.
7. **Re-plans run from the start.** (Amended by ADR 0047: a fault inside a branch or loop whose `pc` is above the bottom label ends the run instead.) A re-plan executes the new plan from its beginning, so calls made by a failed attempt are made again. The planner sees only `code at node_path` for each failed attempt.
8. **Open-world sinks** accept only labels that are `public` with readers `ANY`.
9. **Every plan answers.** (Added 2026-12-22.) A run without an answer tells the user nothing, so every way through a plan must reach an `answer`: in the main body, or in both branches of an `if` there. One inside a `for_each` does not count, because the list may be empty. A plan without one fails the static check with `PLAN_INVALID` at `/body` before any call, and the planner is told this rule. The run status `completed` (ended without an answer) is gone.

## Consequences

The static pre-check never rejects a plan that some run could execute legally, at the price of missing violations that depend on data. The runtime's own check before sending, and the gateway, catch those. Re-running calls after a re-plan can repeat non-consequential reads; consequential calls are guarded by the same checks each time.

## Differs from the original specification?

No.
