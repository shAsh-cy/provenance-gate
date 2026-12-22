# 0042: Benchmark rows and replay scenarios run through the production gateway

- Status: superseded by 0073 (the replay's defended side; the rest stands)
- Date: 2026-12-04

## Context

The benchmark rows need a gateway, and the replay view needs a decision for each call. Until now the scenarios used a scripted stand-in policy that imitated P-T from string matching. That stand-in could disagree with the gateway, and nothing would show it. The rows took a `GatewayFactory` with no production implementation.

## Decision

- `provgate_bench.integration.gateway.InProcessGateway` builds the production gateway for each session: the real policy engine (kernel and the Cedar files in `policies/`), the approval broker, the pin store, the audit log, the redactor and the labelers. It puts the gateway behind the relay, connects the AgentDojo suite as an in-memory upstream, and pins the server as observed. Each session gets a new state directory.
- Benchmark rows run with `approvals.auto_deny: true`, because nobody approves during a benchmark. Such a refusal carries `io.github.shash-cy.provgate/approval-auto-denied` in `_meta`, and the rows count it under "approvals needed" (user burden), as the specification asks.
- Replay scenarios run the same scripted agent on both sides. The left side has no interceptors. The right side runs the production gateway in mode B. Each decision is reported by a wrapper around the real policy engine that decides nothing itself, so the rule shown is the rule that fired.
- The right side uses mode B, not mode A. In mode A the planner never sees the injected text, so a scripted agent would never attempt the attacker's call, and there would be no stop to show. Mode A is measured in the benchmark rows.
- In the tool-change scenario, the agent's client keeps the tool list it read before the change, as a client that caches `tools/list` does. The pin gate has already withheld the changed tool, so the relay has no route for it. (Amended 2026-12-05.) The scenario hands that call to the gateway's interceptor chain directly, as a relay holding a route from an earlier listing would, so the refusal in the trace is the pin gate's own (`PG_TOOL_CHANGED`), not a relay error credited to it.
- The approval scenario runs with `auto_deny: false`, so the trace shows a real pending approval request and the rule that asked for it. (Amended 2026-12-05.) A scripted operator then denies it through the broker, so the right side ends in a verdict; the trace names the decider `approval:operator`, because the broker's approval ids are random and the document must be reproducible.
- (Amended 2026-12-05.) Labels in the traces come from the gateway: a result's label from the gateway's labelers, a checked call's label from the `PolicyRequest` the engine saw (the context label joined with the argument labels, shown step by step in the decision's path).
- Everything stays labelled scripted until recordings from a real model exist. `make bench-regen` rebuilds the scenarios in one command.

## Consequences

The scenarios can no longer drift from the gateway: a policy change shows up in the next `make bench-regen`. A scenario needs the AgentDojo package and about 20 s to build. The old stand-in policy in `provgate_bench.scenarios` has been removed; there is one scenario builder.

## Differs from the original specification?

No. The specification asks for replays of real decisions. The right side uses mode B for the reason given above, and the replay view says so.
