# 0075: Plans and parser answers are requested under a JSON Schema the provider may enforce

- Status: accepted for Ollama (measured 2026-12-22); for Gemini the `openai` route, enforced in the live probe of 2026-12-22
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
- The record cache key is the SHA-256 of the path and the body that are sent, after every rewrite: tools in one order, a schema in the provider's subset, thinking settings, context window. Two requests share an answer only when the provider would see no difference. (Before, it was the hash of the request ahead of the wire format, so rows that sent the same tools in another argument order shared one answer.)
- Every wire format sorts the tools by name and the keys of their declarations and of the calls in the history. The schema's own key order is kept, because a provider writes properties in that order.
- When a provider itself says that it does not support the schema, or that the schema is too complex (HTTP 400 or 422, an error code for it or a sentence about it), the request is asked once more without the schema. This is safe for the reason above. The refusal is recorded once for the model, the role and the schema, so no later request asks with that schema again and the recordings replay in any order. The answer is stored under the request without a schema, and the case records `without_schema`; the row's `status_note` says how many of its cases were measured that way. The fallback is decided per schema, and a schema names a suite's tools, so a row can hold both kinds. A message that only mentions a schema is not taken for a refusal: nothing is stored.
- An error that rejects what the model wrote is an answer of the model, not a failure: Groq's best-effort check ("Generated JSON does not match the expected schema") and `failed_generation`, the errors of Ollama's tool call parsers, and either of them passed on by OpenRouter. It is read as an invalid plan, parser value or final answer, with the model's text when the provider returns it. Leaving it out would let a later run turn a failure into a pass. Gemini reports the same kind with HTTP 200 and a `finishReason`.
- An outage of the provider (500, 502, 503, 504), a rate limit and an unreadable answer are waited out; after that the case is not measured, or the run pauses (`docs/BENCHMARK.md`, "Rate limits and outages"). Any other error stops the run with one sentence that names the provider and the status.
- A tool whose name the prompt sanitiser would change is offered in neither the prompt nor the schema: shown as it is it could carry hidden text, and shown sanitised it would name a tool that does not exist.
- `gemini-native` is a wire format behind the same `LLMClient`, next to `openai` and `ollama-native`. It rewrites the schema into Google's documented subset. The rewritten schema accepts more than the original (it drops bounds, lengths and patterns), which is safe because of the rule above. Google's OpenAI-compatible route gets the same rewrite (`schema_subset = "gemini"`), because the documented limits belong to the model's structured outputs and not to one route.
- Thought signatures are kept on tool calls and returned with them, on both Gemini routes. `reasoning_effort` for a role with thinking off is a provider setting (`effort_off`), `minimal` for Gemini.
- One command decides whether a route enforces a schema. It sends 6 requests, records them in the quota ledger and never uses the record cache:

  `uv run --frozen python -m provgate_bench.schema_probe --model gemini:gemini-3.5-flash-lite --route openai`

  Exit status 0 means enforced, 1 not enforced, 3 inconclusive (the model kept to the schema without being sent it, or an answer was cut off), 4 a request failed. If `openai` is not enforced, run it with `--route gemini-native` and set `api = "gemini-native"` for that provider in `configs/providers.toml`.

## Consequences

- A plan that matches the schema can still fail the static checks. `make model-check` reports the two kinds of error separately; the numbers are in `docs/BENCHMARK.md`.
- No recording from before the change of the cache key is reused: all 505 in `bench/cache/llm` are misses. They are kept.
- The schema names the approved tools to the provider. The planner's prompt already did.

## Differs from the original specification?

No.
