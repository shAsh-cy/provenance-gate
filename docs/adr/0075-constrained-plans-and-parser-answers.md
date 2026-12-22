# 0075: Plans and parser answers are requested under a JSON Schema the provider may enforce

- Status: accepted for Ollama (measured 2026-12-22); the Gemini route is chosen by a live probe that has not been run
- Date: 2026-12-22

## Context

On 2026-12-14 `qwen3:8b` wrote 1 valid plan in 37 (thinking off). 31 of the 37 answers did not match `schemas/plan.schema.json`. The planner sent its plan language as prose only. Providers offer structured outputs: the request carries a JSON Schema and the provider restricts the answer to it. An OpenAI-compatible route can accept `response_format` and ignore it, so acceptance of the field proves nothing.

Read or measured before deciding:

- Ollama 0.40.25, `qwen3:8b`, 2026-12-22: `python -m provgate_bench.schema_probe` asked for three answers the schema forbids. On `/api/chat` (`format`) and on `/v1/chat/completions` (`response_format`) all three broke the schema when it was not sent and satisfied it when it was. Properties are generated in the order the schema lists them. The schema adds no prompt tokens.
- Gemini, documentation read on 2026-12-21: `generateContent` takes the schema in `generationConfig.responseFormat.text`, supports a subset of JSON Schema and ignores the rest, and answers 400 to a schema that is too complex. The pages for the OpenAI-compatible route show `response_format` and state no guarantee. Gemini 3 answers 400 when a function call is returned without its thought signature.
- OpenRouter and Groq: not checked. No request was sent to a cloud provider for this record.

## Decision

- The planner sends `plan_output_schema(catalog)`: the shipped plan schema with a call's `tool` limited to an enum of the approved tool names. The quarantined parser sends a schema that allows either `{"value": ...}` of the declared type or the fixed `{"status": "NOT_ENOUGH_INFORMATION"}`, not both and not neither.
- Enforcement by a provider is a convenience that saves re-plans. It is not a security control. Every plan still passes the loader, the static checker and the gateway, and every parser answer the full type check, exactly as before. A test gives the planner a client that ignores the schema and checks that the plan is refused.
- The schema is part of the request, so it is part of the record cache key. A recording made without it, or with another tool list, does not answer a request that carries it.
- `gemini-native` is a wire format behind the same `LLMClient`, next to `openai` and `ollama-native`. It rewrites the schema into Google's documented subset. The rewritten schema accepts more than the original (it drops bounds, lengths and patterns), which is safe because of the rule above. The route is part of the cache key when it is not the default.
- Thought signatures are kept on tool calls and returned with them, on both Gemini routes. `reasoning_effort` for a role with thinking off is a provider setting (`effort_off`), `minimal` for Gemini.
- One command decides whether a route enforces a schema. It sends 6 requests, records them in the quota ledger and never uses the record cache:

  `uv run --frozen python -m provgate_bench.schema_probe --model gemini:gemini-3.5-flash-lite --route openai`

  Exit status 0 means enforced, 1 not enforced, 3 inconclusive (the model kept to the schema without being sent it, or an answer was cut off), 4 a request failed. If `openai` is not enforced, run it with `--route gemini-native` and set `api = "gemini-native"` for that provider in `configs/providers.toml`.

## Consequences

- A plan that matches the schema can still fail the static checks. `make model-check` reports the two kinds of error separately; the numbers are in `docs/BENCHMARK.md`.
- Recorded planner and parser answers from before this change are not reused for a new run.
- The schema names the approved tools to the provider. The planner's prompt already did.

## Overrides the build prompt?

No.
