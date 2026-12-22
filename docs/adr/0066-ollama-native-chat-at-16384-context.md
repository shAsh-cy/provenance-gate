# 0066: The local model is called through Ollama's native chat with a 16,384-token context

- Status: accepted
- Date: 2026-12-14

## Context

Measured on 2026-12-14 on the build machine (NVIDIA GeForce RTX 4060 Laptop GPU, 8,188 MiB; Ollama 0.40.21 on the Windows host; `qwen3:8b`, 8.2B parameters, Q4_K_M, model maximum context 40,960), through the bridge of ADR 0065:

- The running server loads models at a 4,096-token context. The Windows user variable `OLLAMA_CONTEXT_LENGTH=16384` was not picked up by it; that needs a restart of the app on the host.
- `/v1/chat/completions` (OpenAI-compatible) with `"options": {"num_ctx": 8192}` in the body answered, and `/api/ps` still reported `context_length` 4096 afterwards: the OpenAI-compatible endpoint cannot set the context. Ollama's documentation says the same and points to a Modelfile, which would mean creating a model on the host.
- The largest requests of the scripted smoke run (12 cases on every row), counted by Ollama's own `prompt_eval_count`: the `provgate-A` planner prompt is 4,274 tokens (18,959 characters, 4.4 characters a token); the largest agent prompts are 1,512 to 3,006 tokens. The planner asks for up to 4,096 output tokens. One planner request therefore needs about 8,400 tokens of context, twice the server default; Ollama would cut the prompt without an error. Real model runs have longer conversations than scripted ones.
- `/api/chat` with `options.num_ctx` loads the model at the requested context. `/api/ps` after a request, with generation speed on a 457-token prompt and 256 output tokens, thinking off:

| `num_ctx` | `context_length` | `size` (bytes) | `size_vram` (bytes) | On GPU | Output tokens a second |
|---|---|---|---|---|---|
| 4,096 (server default) | 4,096 | 5,586,592,726 | 5,586,592,726 | 100% | not measured |
| 8,192 | 8,192 | 6,194,766,806 | 6,194,766,806 | 100% | 45.5 |
| 12,288 | 12,288 | 7,224,279,693 | 6,293,752,380 | 87.1% | 29.4 |
| 16,384 | 16,384 | 7,837,298,195 | 6,294,171,811 | 80.3% | 22.7 |

Loading the model at a new context took about 22 s.

## Decision

- The Ollama provider uses the native `POST /api/chat` with `"stream": false`, `options.num_ctx`, `options.num_predict` (the request's max tokens), `options.temperature`, `options.seed`, `format` for a JSON schema and `think` per role. It is a second wire format inside the one client class (`provgate_agent.llm.wires.OllamaNativeWire`); transport, quota, retries, the record cache and the context check are shared with every other provider. Native tool calls carry no id; the client numbers them `call_0`, `call_1`, in order.
- `qwen3:8b` runs at `num_ctx = 16384` (`configs/providers.toml`). 8,192 would keep the whole model on the GPU but cannot hold one planner request with its output allowance. 16,384 holds it with room for longer agent conversations, at 80.3% on the GPU and about half the generation speed of 8,192. The split is accepted because it is measured and recorded here.
- The client never assumes more context than the model is loaded with. Before sending, it over-estimates the request (prompt characters / 3, tools and schema included, plus max tokens) and refuses a request above `num_ctx` with `ContextExceededError`; nothing is sent and nothing is cut. The scheduler counts such a case as not measured (`not measured (context)`), never stores it, and tries it again on the next run. After an answer, a prompt plus output that reached `num_ctx` is counted (`context_full`) in the case's timing. `make keys-check` and model-check reports print `/api/ps`'s `context_length` and GPU share.
- The context window and thinking settings are part of the record cache key and of the lane configuration, so a changed setting never reuses another setting's answers or mixes into its results.

## Consequences

- One planner request and the agent conversations seen so far fit; a request that does not is reported, not silently truncated.
- About 20% of the model is in system memory, and generation runs at roughly half the speed of a fully loaded 8,192 context. Seconds per request are recorded per case and by model-check, and `make bench-project` uses them for the wall time of the local column.
- Requests that alternate between contexts make Ollama reload the model (about 22 s). Every row of the local column uses the same `num_ctx`, so a run reloads only when something else used the model in between.
- If the host fix of ADR 0065 is applied and `OLLAMA_CONTEXT_LENGTH` is set, nothing here changes: `num_ctx` is sent with every request.

## Differs from the original specification?

Partly. Section 9 says all providers are called through one OpenAI-compatible client class. They still are one class with one configuration per provider, but the local provider speaks Ollama's native chat format, because the OpenAI-compatible endpoint cannot hold the requests the benchmark sends (measured above).
