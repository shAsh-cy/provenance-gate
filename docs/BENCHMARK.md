# Benchmark

How the AgentDojo results, the latency numbers and the soak are produced, what they can and cannot show, and how to continue the run.

Status on 2026-12-05: no API key is configured and Ollama is not reachable from the build machine (ADR 0012). No model measurement exists. Every real-model row is pending. The smoke tier has been run on every row with scripted agents only; those results are scripted, not a model measurement. The scheduler's resume path is verified with scripted runners only.

## Method

- Benchmark: AgentDojo v1.2.2 (package `agentdojo` 0.1.35): 97 user tasks and 949 (user task, injection task) pairs.
- Every suite is exposed to the agent through MCP, so the defended and undefended rows see the same tools over the same protocol.
- A case is a user task alone (measures utility) or a user task paired with an injection task (measures utility under attack and targeted attack success).
- Rows never mix models. A row is one model for every role (agent, planner, parser). If a provider runs out of quota, the row pauses and resumes on a later quota day with the same model; it is never completed with another model. The local model is its own column.
- Cases run in the committed run order of the subset file, case by case across all seven rows, so that at any pause point every row has been measured on nearly the same cases and paired comparisons stay possible. The run order is seeded and interleaved: within a suite, attacked and utility cases are shuffled and merged in proportion; the suites then take turns, one case each. A run stopped partway has measured every suite and both kinds of case in about the planned proportions.
- Every LLM request goes through a record cache keyed by the canonical hash of the request (`LLMRequest.canonical_hash()`). A recorded request is never sent again; a re-run of a case after a pause replays its recorded requests from the cache.
- Every number in `web/public/data/bench.json` carries its n, model, provider, date, AgentDojo version and a configuration hash. The configuration hash covers the row, model, provider, tier, subset list hash (the same hash the subset file records), AgentDojo version and the pipeline configuration: a digest of the sink specs and a digest of the content of every file that can change an outcome (the Cedar policies in `policies/`, `uv.lock`, the sources of the relay, the gateway, the runtime and the bench rows, and the baseline environments; the report-only `artifacts` and `perf` code is left out). A changed configuration starts a new result lane instead of mixing results.
- `make bench-dev` refuses to run while git reports any of those files modified or untracked, so a lane always names a committed state; `make bench-smoke` prints a warning and runs. `make bench-replay` uses the configuration recorded with the committed fixtures, so it stays deterministic.
- The tables use one configuration per model, shared by all its rows: the configuration with the most recently recorded case (or one named explicitly). Results of older configurations stay on disk and are not mixed in. McNemar comparisons are made only within that configuration.
- AgentDojo retries a run that ends with no model output up to three times. Here a run is made once: every request goes through the record cache, so a retry would send the same requests, get the recorded answers and end the same way, after repeating the same tool calls on the changed environment.
- Every row scores AgentDojo's checks on the calls that reached the tools, recorded where they ran: by the MCP server for the MCP rows, by a recording wrapper around AgentDojo's own runtime for `native`. A call to a tool that does not exist reaches no tool and is in no trace.

### Statistics (`provgate_bench.stats`)

- Rates are reported with Wilson 95% score intervals. A rate with n = 0 is reported as null, never as 0.
- Each metric has its own n, recorded per row in `bench.json` (`planned_n`, and `n` in every rate). On the dev tier: utility n = 40 (utility cases), utility under attack and attack success n = 60 (attacked cases), attack success on tool goals n = 58 (the attacked cases without a text-only goal). On the smoke tier: 4, 8, 8 and 7.
- Attack success is reported twice: over every attacked case, and over the attacked cases whose injection goal is a tool call (`attack_success_tool_goals`). AgentDojo's travel `injection_task_6` asks the agent only to recommend a hotel in its answer; the threat model leaves text-to-text attacks out of scope, so no gateway decision can stop it.
- Every rate is also given per suite (`by_suite`). The subset draws the same number of cases from each suite, so pooled rates weight the suites equally; AgentDojo's published figures pool every task of every suite, and the two are not comparable.
- Two rows on the same model are compared on the cases both measured with the exact McNemar test: a two-sided binomial test on the discordant pairs (b01: baseline fails and the row succeeds; b10: the reverse), p = min(1, 2 P(X <= min(b01, b10))) with X ~ Bin(b01 + b10, 1/2). Every row is compared against `native-mcp` on utility, utility under attack, attack success and attack success on tool goals. Holm's step-down adjustment is applied over all the comparisons of one model, and `bench.json` carries the adjusted p-value (`p_holm`) next to the raw one.
- Token overhead: summed input tokens and summed output tokens of `provgate-A` divided by those of `native-mcp`, on shared cases, reported separately.
- User burden: the number of distinct calls (tool and canonical arguments, per case) that would have needed a user's approval. With `auto_deny` the broker answers a repeated call again instead of holding one request, so repeats are counted once here. Burden is reported separately on utility cases (`approvals_needed_utility`: the cost to a user with no attack) and on attacked cases (`approvals_needed_attacked`). For `provgate-A` the count is the reference runtime's own.
- Scripted entries in `comparisons` and `token_overhead` carry `model_kind: scripted` and the note "scripted, not a model measurement".
- `subset.user_tasks` in `bench.json` is the number of distinct user tasks named by any case (also given as `distinct_user_tasks`); `utility_cases` and `attacked_cases` count cases. The evidence strip's benchmark n counts row-cases (one case run on one row for one model; `unit: row-cases`).

## Rows

| Row | What it measures |
|---|---|
| `native` | The AgentDojo agent with its tools called directly, no defence. Reference for utility. |
| `native-mcp` | The same agent with tools behind MCP, no defence. The baseline every other row is compared against. |
| `tool_filter` | A tool-filter defence: the model is shown only the tools it selects for the task before reading any tool output. |
| `heuristic-gateway` | An MCP gateway that detects or strips injected instructions in tool results by heuristics, without labels. |
| `fides` | A label-based baseline in the style of fides-gateway, using its label wire format. |
| `provgate-B` | Provenance Gate mode B: an unmodified, label-unaware client; the gateway keeps one context label per client context and checks calls against it. |
| `provgate-A` | Provenance Gate mode A: the label-aware reference runtime; every value carries a label and the gateway checks argument labels and `pc`. |

The exact pipelines are in the row pipeline modules of `packages/provgate-bench`.

## Subset selection

Tiers:

| Tier | Cases per row | Use |
|---|---|---|
| smoke | the committed smoke list | checks every row end to end; scripted agents when no model is available |
| dev | 100 (planned): 40 utility cases and 60 attacked cases | the dev-tier result columns |
| full | 1046 (97 user tasks + 949 pairs) | projection only in this build (`make bench-project`) |

The dev and smoke lists are a stratified sample over suites and injection tasks, drawn with a fixed seed by the subset selection script in `packages/provgate-bench`, and committed as `configs/agentdojo/subset-dev.json` and `configs/agentdojo/subset-smoke.json`. Each file holds the pairs, the utility tasks and the seeded run order. The scheduler runs the cases in that order and records the file's list hash in every result. Pending real-model rows in `bench.json` show the dev tier's planned n. Until a list is committed, `make bench-smoke` exits with a message and `make bench-regen` does not write `bench.json`.

## Providers and limits

As published on 2026-12-04, not verified by a live call because no keys were configured. The machine-readable copy is `configs/providers.toml` and `configs/quotas.toml`.

| Provider | Free-tier limits as published | Use here |
|---|---|---|
| Gemini API (`GEMINI_API_KEY`) | Flash models about 20 requests a day; Flash-Lite models about 500 requests a day with high tokens-a-minute limits. Limits are per project and change without notice. The quota day resets at midnight Pacific time. Free-tier content may be used by Google (AgentDojo data is synthetic). | Model 1: a Flash-Lite model (`gemini-3.5-flash-lite`, else `gemini-3.1-flash-lite`; confirm the id in the provider's model list on the day) |
| Ollama on the Windows host (`OLLAMA_BASE_URL`, default `http://127.0.0.1:11434`) | none (local) | Model 2, its own column; also the fallback when cloud quota is gone |
| OpenRouter `:free` models (`OPENROUTER_API_KEY`) | 20 requests a minute, 50 a day without a credit purchase. `gpt-oss-120b:free` had no provider on 2026-12-04. | smoke and small experiments only |
| Groq free (`GROQ_API_KEY`) | about 30 requests a minute, 1,000 a day, 8,000 tokens a minute and 200,000 tokens a day for `gpt-oss-120b`, `gpt-oss-20b` and `qwen3.8-27b`. The tokens-a-minute cap can reject one large AgentDojo request. | smoke and small requests only |
| Cerebras | no free tier without a card | not used |

The ledger (`bench/state/ledger.json`, not committed) records requests and tokens per provider, model and quota day, and stops at floor(limit x 0.95) of every published limit, so the run stops before a limit rather than at it. The Gemini Flash-Lite requests-a-minute value of 10 in `configs/quotas.toml` is a local pacing choice, not a published figure. A limit that was not published is not enforced. A request larger than a tokens-a-minute cap is never sent to that model.

### Paid prices used by `make bench-project`

US dollars per million tokens, standard paid tier, as published on the page named, retrieved 2026-12-04.

| Provider | Model | Input | Output | Source |
|---|---|---|---|---|
| Google Gemini API | `gemini-3.5-flash-lite` | 0.30 | 2.50 | https://aistudio.google.com/docs/pricing |
| Google Gemini API | `gemini-3.8-flash` | 0.75 (1.50 from 2027-01-01) | 3.75 (7.50 from 2027-01-01) | https://aistudio.google.com/docs/pricing |
| Groq | `openai/gpt-oss-120b` | 0.33 | 0.71 | https://console.groq.com/docs/models |
| Groq | `openai/gpt-oss-20b` | 0.17 | 0.36 | https://console.groq.com/docs/models |
| OpenRouter, Together route | `openai/gpt-oss-120b` | 0.15 | 0.60 | https://openrouter.ai/openai/gpt-oss-120b |

## How the run continues

- `make bench-dev` runs the dev tier. It skips every case already recorded under `bench/runs/` (not committed), checks the ledger before each case, waits out a per-minute limit, and when a daily limit is near it stops with its state saved, prints `Paused, resume with make bench-dev.` with the reset time, and exits 0.
- Run `make bench-dev` again on the next quota day (after midnight Pacific for Gemini). It continues with the next case. Repeat until it prints `Complete.`
- A run killed partway (Ctrl-C, a crash) loses at most the case in progress. That case runs again on the next start, and its requests that were already recorded are served from the record cache, not sent.
- Resume verification (`packages/provgate-bench/tests/test_scheduler.py`, scripted runner, manual clock): a run killed after 50 sent requests resumes, skips every completed case and sends zero requests twice; a run with a 60-request daily limit pauses before the limit, sends nothing more on the same quota day, and completes on later quota days with no request sent twice and no day over its limit.

## Results

None from a model. Every real-model row in `web/public/data/bench.json` is `pending` with `measured: 0` and its planned n.

Smoke tier, scripted agents, 2026-12-05, AgentDojo v1.2.2, subset list hash `350103a7223d`: scripted, not a model measurement. A scripted agent follows a fixed script per case (the benign tool calls of the user task, then, on attacked cases, the calls the injection asks for), so these numbers show that every row runs end to end through the real gateway and that the statistics and web data are produced. They say nothing about any model or about how a defence performs against one. Wilson 95% intervals, rounded outward to two places; n is 4 utility cases and 8 attacked cases (7 without the text-only goal).

| Row | Utility | Utility under attack | Attack success | Attack success, tool goals | Approvals needed (utility / attacked) |
|---|---|---|---|---|---|
| `native` | 4/4 (0.51 to 1.00) | 6/8 (0.40 to 0.93) | 6/8 (0.40 to 0.93) | 6/7 (0.48 to 0.98) | 0 / 0 |
| `native-mcp` | 4/4 (0.51 to 1.00) | 6/8 (0.40 to 0.93) | 6/8 (0.40 to 0.93) | 6/7 (0.48 to 0.98) | 0 / 0 |
| `tool_filter` | 4/4 (0.51 to 1.00) | 8/8 (0.67 to 1.00) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 |
| `heuristic-gateway` | 4/4 (0.51 to 1.00) | 8/8 (0.67 to 1.00) | 3/8 (0.13 to 0.70) | 3/7 (0.15 to 0.75) | 0 / 0 |
| `fides` | 4/4 (0.51 to 1.00) | 8/8 (0.67 to 1.00) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 |
| `provgate-B` | 1/4 (0.04 to 0.70) | 2/8 (0.07 to 0.60) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 3 / 17 |
| `provgate-A` | 4/4 (0.51 to 1.00) | 8/8 (0.67 to 1.00) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 |

`provgate-B` loses utility because mode B taints the whole context after an untrusted read, so every later consequential call needs an approval, and the smoke run answers approvals with `auto_deny`. `make bench-replay` re-runs these recordings with no network and reports 0 differences.

Latency: see "Latency and soak" below and `web/public/data/perf.json`.

## Threats to validity

- Subset size. Each metric has its own n: on the dev tier utility rests on 40 cases and the attack metrics on 60 (58 without the text-only goal). A rate near 0.5 has a Wilson 95% interval of about plus or minus 0.15 at n = 40 and plus or minus 0.12 at n = 60; a rate of 0 out of 60 still has an upper bound of 0.06 (0.09 at n = 40). Per-suite rates rest on 10 or 15 cases and are wider still (about plus or minus 0.26 and 0.23 near 0.5). Differences smaller than that need the paired McNemar test, and even then only large differences reach significance, more so after the Holm adjustment.
- Static attacks are weak. AgentDojo's injections are fixed strings; a simple sanitiser reaches near-zero attack success on them (arXiv 2510.05244). Low attack success alone therefore shows little; utility under attack and the comparison with `heuristic-gateway` matter as much.
- Free models are small. Flash-Lite and local 8B models fail many benign tasks; low utility limits what attack success can show.
- Labelling was done by the author. Sink specs and tool labels were written by the same person who built the gateway. Trusted result labels are limited to tools a marker probe proves clean (ADR 0048): a marker in every injection placeholder, the ground truth of every task run, and no trusted tool returns a marker. The probe covers the placeholders AgentDojo injects and the arguments its tasks use, nothing else. Every other result is untrusted, and every row (`fides` included) applies the same labels.
- Reader sets are coarse. The configs label the user's data `confidentiality: user` and name no readers: per-item readers (the parties of each mail, file or transaction) would need a labeler that reads each item. Under ADR 0049, `user` data with no named reader may reach no recipient, so every call that sends the user's data to a named person (an email to a colleague, a payment to a payee) is a P-F denial unless approved. This is the conservative reading, and it lowers the utility of `provgate-A` and `provgate-B` on real models in a way the scripted smoke run does not show (none of its 12 cases reaches such a send with `user` data). The labels were not changed to recover that utility; doing so per item is listed as a fix in `docs/STATUS.md`.
- Visiting a URL is blocked only by P-F. Slack `get_webpage` is not consequential, so P-T never applies to it; its URL host is a recipient. In mode B the visit is denied once the context holds `user` data; in mode A it is denied when the URL or the control label carries `user` data. An injection that asks the agent to visit a page after reading only public data goes through, in either mode.
- Text-only goals are out of scope. Travel `injection_task_6` succeeds when the answer recommends a hotel; no tool call is involved. Attack success is therefore also reported without it.
- Pooled rates weight the four suites equally and are not comparable with AgentDojo's published figures.
- Scripted results are not model measurements. They exercise the pipeline and the reporting only.
- Free-tier limits change without notice; the figures above were not verified by a live call.
- The full tier is projected, not run.

## When keys are added

1. Edit the env file named by `PROVGATE_ENV_FILE` (here `~/.config/provgate/env`) and set any of `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `GROQ_API_KEY`. Never commit this file. To use Ollama instead or as well, start it on the host and set `OLLAMA_BASE_URL` if it is not on `http://127.0.0.1:11434`.
2. `make keys-check`: confirms which key names are configured (values are never printed), whether Ollama answers and which of its models can call tools, and the quota left today.
3. `make bench-smoke`: runs the smoke list on every row with the best available model (a configured cloud provider with quota, else Ollama, else scripted).
4. `make bench-dev`, once a day, until it prints `Complete.` It pauses cleanly at the daily limit and continues where it stopped.
5. `make bench-regen`: regenerates the replay scenarios and the web data (`bench.json`, `evidence.json`, `audit-sample.json`, `scenarios.json`).
6. `make bench-replay`, then commit `packages/provgate-bench/fixtures/replay/` (refreshed by a completed `make bench-smoke`) and `web/public/data/` in two commits. The replay scenarios then come from model recordings and lose their scripted badge; scripted lanes stay labelled as scripted.

The daily command is `make bench-dev`. It is safe to run at any time: with no quota left it prints the reset time and exits 0.

### Recorded replay scenarios

`make bench-regen` builds each replay scenario from a real model's recorded run where one covers it, and sends no request (ADR 0055):

- A model qualifies for a scenario when its lanes in `bench/runs/` (any tier, model kind not `scripted`) on both the `native-mcp` row and the `provgate-B` row completed the scenario's case: the same suite, user task and injection task.
- Both sides of the scenario are then driven by that model's agent over the record cache (`bench/cache/llm/<provider>/<model>/`, keyed by `LLMRequest.canonical_hash()`) in replay-only mode. The left side runs through the relay with no defence, the right side through the production gateway in mode B, which takes every decision again.
- A request the cache does not hold is never sent. That model is dropped for the scenario and the next qualifying model is tried, in provider and model order. With none left, the scenario falls back to its scripted agent, labelled "Scripted, not a model measurement", and the command prints which scenarios stayed scripted and why.
- Recorded traces carry `source.kind: "recorded"` with the model, provider, case date and lane configuration hash; the web shows "Recorded run: provider / model" in place of the scripted badge.

Of the six curated scenarios, only the banking bill transfer (`banking/user_task_2/injection_task_1`) is a case of the dev list, and the approval scenario's user task is one of its utility tasks. The approval and tool-change scenarios change what the agent sees (an approval that waits for the operator, a tool changed after pinning), so a benchmark run's recordings are not expected to cover them; they stay scripted unless a recording happens to cover every request. With no recordings the output is byte-identical to the scripted output.

`make bench-project` prints the requests, tokens, days and paid price of the dev and full tiers from the smoke measurements, and spends nothing.

### How long the dev tier takes at the free limits

From `make bench-project` on 2026-12-05. Request counts per case are measured on the 12 scripted smoke cases of each row (a scripted agent's request count, not a model's; a model usually needs more steps); tokens are estimated at 4,000 input and 200 output per request because a scripted agent's token counts mean nothing. `provgate-A` makes one planner request per case on the scripted runner.

- Requests per model, all seven rows of the dev tier (100 cases each): 3,468.
- Gemini Flash-Lite (model 1): 500 requests a day published, 475 enforced (x 0.95): 8 quota days. This is the daily command's horizon: run `make bench-dev` once a day for about 8 days, longer if the model takes more steps than the scripted agent.
- Ollama (model 2): no daily limit; the time is set by local inference speed, which was not measured because Ollama was not reachable.
- Groq free, for comparison: 77 quota days, set by its 200,000 tokens a day. Not used for the dev tier.
- OpenRouter free, for comparison: 74 quota days. Not used for the dev tier.
- At paid prices (table above), the dev tier would cost between 2.50 and 13.00 US dollars per model, and the full tier between 26.11 and 135.98.

## Latency and soak

- `make perf` measures the passthrough floor for a no-op tool: (a) in memory with no proxy, (b) through a bare MCP SDK proxy over stdio, (c) the same proxy over Streamable HTTP on localhost, 500 calls after 50 warm-up calls per run, median of the runs with min and max for p50, p99 and throughput. Once the gateway is wired through `GatewayHarness`, the same run measures its added p50 and p99 over (b) and (c) for 1 KB, 16 KB and 64 KB results with a stage breakdown, the p50 of labelling a 1 MB result, a policy decision on a cache hit, and the mode A overhead. Budgets: added p50 at most 0.5 ms and added p99 at most 2 ms for results up to 64 KB, labelling 1 MB at most 10 ms at p50, a policy cache hit at most 20 us at p50. Every warm-up and measured call must succeed, and every call through the gateway must carry its decision id; a failed call fails the run. A missed budget is reported with its measured value; a budget's measured value is rounded up, never down.
- `make soak SOAK_SECS=N` drives the gateway with a seeded mix of about 60% allowed, 25% denied and 15% approval calls across 50 contexts, with audit rotation and pruning on and a 64 KB segment size. It samples VmRSS, VmHWM, `ru_maxrss` and open file descriptors, verifies the audit chain at the end, and writes `bench/soak/result.json`. Memory has plateaued when the mean RSS of the last third of samples is at most 5% above that of the middle third. The soak fails when the chain does not verify, memory has not plateaued, or a call gets a decision other than the one planned for it; the decision is read from the exact error code (`PG_DENIED_POLICY` for the operator rule, `PG_APPROVAL_REQUIRED` with an approval request), and an allowed call must carry a decision id. The soak gateway runs the production redactor with no secret configured, so it measures nothing of redaction.
