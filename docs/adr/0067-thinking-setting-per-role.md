# 0067: Thinking on or off per role, fixed per model column

- Status: proposed (setting provisional until `make model-check` measures both)
- Date: 2026-12-14

## Context

`qwen3:8b` thinks by default: on 2026-12-14 a request to `/v1/chat/completions` with "/no_think" in the prompt still returned a `reasoning` field, and with a small `max_tokens` an empty `content`. Thinking spends output tokens (the local model generates about 23 tokens a second at the context of ADR 0066) and can exhaust `max_tokens` before any answer, but it may also make plans and parser answers more often valid.

Documented ways to turn it off per request, checked on 2026-12-14:

- Ollama native `/api/chat`: `"think": false` ("request no thinking output"); the reasoning otherwise arrives in `message.thinking`.
- Ollama OpenAI-compatible endpoint: `reasoning_effort` (or `reasoning.effort`); `"none"` requests `false` on models that support turning thinking off. Measured: `reasoning_effort: "none"` on `/v1/chat/completions` returned no `reasoning` field.
- Gemini's OpenAI-compatible endpoint maps `reasoning_effort` to its thinking settings, and its documentation says reasoning cannot be turned off for Gemini 3 and later models. Groq returns reasoning in `message.reasoning` (`reasoning_format`). OpenRouter returns `reasoning` and `reasoning_details`.

## Decision

- The setting lives once per model in `configs/providers.toml` under `model_settings."<model>".think`, per role (`planner`, `parser`, `agent`). Every row of that model's column uses it. A role not named gets the model's default. The client sends `think` on Ollama's native chat and `reasoning_effort: "none"` on the OpenAI-compatible format when a role is set to off.
- The setting is part of the record cache key and of the lane configuration, so recordings and results made with one setting are never used for the other.
- `make model-check MODEL=<provider:model>` runs the 10 fixed tasks with the planner and the parser set to thinking on and to thinking off, and reports plan validity, parser validity, utility, tokens and seconds per request for each.
- Until that measurement is made, `qwen3:8b` has thinking off for every role, the cheaper setting. The measured choice and its numbers replace this paragraph; if thinking on wins, the configuration changes and the lanes start again under the new configuration hash.

## Consequences

- Both settings can be measured on the same tasks and compared without one serving the other's cached answers.
- The local column's dev-tier lanes should not start until this ADR is accepted with numbers, or they would be recorded under a setting that may change.

## Overrides the build prompt?

No.
