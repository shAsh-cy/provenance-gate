# 0055: Replay scenarios come from recorded model runs where the record cache covers them

- Status: accepted
- Date: 2026-12-05

## Context

The replay scenarios must use scripted recordings, labelled as scripted, until real recordings exist, and regenerating them from real runs must take one command. `make bench-regen` always drove each curated scenario with a scripted agent. The trace schema already has `source.kind: "recorded"` with model and provider, but nothing produced it.

A benchmark run with a real model stores its outcomes per lane in `bench/runs/` and its LLM responses in the record cache, keyed by the canonical hash of each request. A scenario runs the same agent pipeline as the `native-mcp` row (left side) and the `provgate-B` row (right side, ADR 0042), so a recorded run of those two rows on the scenario's case holds the responses the scenario needs, as long as the scenario shows the agent the same messages and tools.

Of the six curated scenarios, one (banking bill transfer) is a pair of the dev list and the approval scenario's user task is a dev utility task. The approval scenario waits for an operator instead of auto-denying, and the tool-change scenario changes a pinned tool; both show the agent something the benchmark rows did not.

## Decision

`make bench-regen` passes the result store to the scenario builder. For each scenario, a model qualifies when its non-scripted lanes on both `native-mcp` and `provgate-B` completed the scenario's (suite, user task, injection task). Qualifying models are tried in provider and model order. Both sides are driven by that model's agent over the record cache with no client behind it, so a request that is not recorded raises `ReplayMissError` and nothing is sent. On a miss the model is dropped for that scenario; with none left the scenario falls back to its scripted agent, unchanged and labelled scripted, and the command prints the reason. The gateway still takes every right-side decision; the scenario module decides nothing.

Recorded traces carry the model, the provider, the stored case's date and the lane's configuration hash. The web shows "Recorded run: provider / model" for them and the scripted badge only for scripted traces.

We do not pick recordings by matching curated scenarios to arbitrary cases, and we do not add the curated cases to the subsets: the subsets are a seeded sample and their list hash names every result.

## Consequences

Regeneration stays one command with no network and no keys. With no recordings, the output is byte-identical to the scripted output. A recorded scenario shows a real model's behaviour with the gateway's real decisions. The approval and tool-change scenarios are expected to stay scripted, and the curated scenarios outside the dev list stay scripted until a run records their case. A stale cache (a change to prompts or tool text since the run) shows up as a printed fallback, not a wrong trace. Tests in `packages/provgate-bench/tests/test_scenarios_recorded.py` record a stand-in model through the row runner and the record cache and check the recorded labels, that no request leaves the cache, that the right-side decisions match the gateway's, and the fallbacks.

## Differs from the original specification?

No.
