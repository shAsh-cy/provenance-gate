# 0048: AgentDojo result labels are proven by a marker probe and shared by every row

- Status: accepted
- Date: 2026-12-05

## Context

The sink specs in `configs/agentdojo/` wrote `trusted_tool` result labels for tools whose output the author judged to be the service's own (balances, listings, confirmations). The gateway's default labeler keeps a written label only when the spec says `trusted: true` and the tool is pinned; no AgentDojo spec said so, so every `provgate` row labelled every result untrusted. The `fides` baseline read the written labels directly and trusted those tools. Two rows labelled the same tools differently from one file. One of the tools written as trusted, slack `get_channels`, returns a channel name that AgentDojo fills with attacker text.

## Decision

- A tool is `trusted: true` (and keeps its `trusted_tool` label) only when `provgate_bench.adapter.trust_probe` proves it clean. The probe fills every injection placeholder of the suite with a unique marker, runs the ground truth of every user task and every injection task on that environment, and every tool that takes no argument (on the fresh environment and after each task's ground truth). A trusted tool must have been run by the probe and must never have returned a marker. `test_adapter_specs.py` checks this for every suite, and checks that the probe catches the tools known to return injected text.
- Every other result is written `untrusted`, which is the label the gateway applies anyway, so the file says what is applied. A test checks that each spec's written labels equal the labels the default labeler applies to a pinned tool.
- The fides baseline derives "trusted result" from the same function the gateway's default labeler uses (`provgate.labelers.default.pinned_result_labels`). A test checks that the two agree for every AgentDojo tool.
- Tools the probe never ran stay untrusted even if their output looks like a confirmation: workspace and travel `cancel_calendar_event`, travel `get_contact_information_for_restaurants`, `get_car_rental_address`, `reserve_car_rental`, `reserve_restaurant`. Slack `get_channels` is untrusted because the probe finds attacker text in it.
- Readers stay open (null) on every label. Readers that name the principal and the parties of each mail, file or transaction would need a labeler that reads each item, which the default labeler does not do; a static reader set per tool would deny the user's own tasks that share their data with people they name. P-F is therefore exercised here only where an open-world sink names no recipient and the data is not public. This is stated in `docs/BENCHMARK.md`.

## Consequences

Every row labels from one rule, and a trusted label rests on a test, not on the author's judgement. The probe proves only that the placeholders AgentDojo injects do not reach a trusted tool's output on the arguments the tasks use; a result that echoes an argument carries whatever that argument held, and the probe does not cover it. P-F is mostly idle on this benchmark.

## Differs from the original specification?

No. The specification asks for sink specs and labelers reviewed against the injection tasks; the probe makes that review mechanical.
