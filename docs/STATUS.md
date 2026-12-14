# Status

Updated by the lead at every gate. Last update: 2026-12-14, iteration 1 started.

## Iteration 1 (in progress)

Started 2026-12-14 from `9c9dc27`. Work items P0-1 to P0-9 and P1 of the iteration brief; each lands with its own ADR.

Preflight, 2026-12-14:

- A stale agent worktree left by the previous run: no process had its working directory there; removed with `git worktree remove --force --force`, branch deleted, pruned.
- Machine idle at start: load 0.18, 10 GB available of 12 GB, swap 4 GB, 6 CPUs.
- Ollama: Windows host, version 0.40.21, process listening on 127.0.0.1:11434 only (Windows side). WSL networking is NAT (eth0 172.18.187.181/20, gateway 172.18.176.1); C:\Users\HP\.wslconfig sets memory=12GB, processors=6, swap=4GB and no networkingMode=mirrored. From WSL, 127.0.0.1:11434, localhost and 172.18.176.1:11434 do not answer. Windows' own curl.exe through WSL interop reaches it (0.14 s per call).
- /api/tags: qwen3:8b (8.2B, Q4_K_M, model max context 40960, capabilities completion, tools, thinking) and glm-5.3-flash:cloud (a remote model on ollama.com; not used: not local and not a provider named in the build prompt).
- One short generation through /v1/chat/completions succeeded (1.8 s wall). The model emitted reasoning although the prompt said /no_think.
- /api/ps after it: qwen3:8b fully on GPU (size_vram 5586592726 = size), context_length 4096. The Windows user environment has OLLAMA_CONTEXT_LENGTH=16384, so the running server process did not pick it up (started before the variable was set).

Consequence: the local model is reached through a WSL-side bridge that runs Windows' curl (ADR 0065), and its context is what `/api/ps` reports. The host-side fix is to restart the Ollama app so it starts with `OLLAMA_CONTEXT_LENGTH=16384`, and to set `networkingMode=mirrored` in `C:\Users\HP\.wslconfig` followed by `wsl --shutdown` (which stops every WSL session).

## Phase

Phases 0 to 3 complete except the final fresh-clone gate, which has not yet passed end to end on one commit (below). Everything else is done except what is listed under "Missed targets" and "Cut". The owner's addendum (no API keys during the build, ADR 0012) replaces the dev-tier start and the real-model smoke run with the resume-path verification and the "When keys are added" steps in `docs/BENCHMARK.md`.

Final gate: not passed end to end on one commit. Three fresh clones ran `make sync && make full`:

| Clone | Commit | Result |
|---|---|---|
| 1 | `e44632f` | `check` passed; `test-full` (Hypothesis at 5,000 examples) failed: `test_runtime_pre_check_agrees_with_the_gateway_kernel` found that mode A argument labels lost `trusted_user` on the wire. Fixed in `9d1ced2` (ADR 0056). |
| 2 | `9d1ced2` | `check`, `test-full` (1,081 passed), `e2e` (28 passed) and `audit-crash` (4 passed, 35 min) passed; `mutants` caught 16 and reported patch 09 as not applying (its context changed in this commit). Patch ported in `681e9f8` and caught alone. `perf`, `lighthouse`, `bench-replay`, `soak`, `pip-audit` and `npm-audit` did not run in this clone. |
| 3 | `681e9f8` | `check` passed (1,014 fast tests, coverage per package, 145 web tests, Playwright smoke 9 passed); stopped by the host during `test-full` because the machine ran low on memory. Not a test failure. |

Outside a clone, on the main checkout: `make audit-crash` passed at `5532dd3` (after the security fixes), `make perf` was recorded at `4fd8196`, the 30-minute soak at `e44632f`, and `make bench-replay` reported 0 differences at `9d1ced2`. To finish the gate: `git clone` the repository to a temporary directory and run `make sync && make full` there on a machine with free memory.

## Build machine

| Item | Value |
|---|---|
| OS | Linux 6.6.87.2-microsoft-standard-WSL2, x86_64, 6 cores, 11 GB RAM |
| Python | CPython 3.13.18 (uv 0.13.10) |
| Node | 26.14.0, npm 11.21.3 |
| Key packages | mcp 2.3.0, fastmcp 4.2.7 (test servers only), cedarpy 4.12.2, agentdojo 0.1.35 (benchmark v1.2.2: 97 user tasks, 949 pairs), agent-framework-core 1.26.0, agent-governance-toolkit 4.1.0 (the heuristic gateway row) |
| Playwright | 1.65.2, Chromium from `~/.cache/ms-playwright` with system libraries from `~/.cache/ms-playwright/syslibs` |
| API keys | Every key in `PROVGATE_ENV_FILE` is empty (ADR 0012) |
| Ollama | Not reachable at `http://127.0.0.1:11434` from WSL |
| Load | Other projects shared the machine; the load average was 7 to 16 during the measurements below |

## Sandbox capability table (this machine, `make doctor`)

| Protection | Available | Detail |
|---|---|---|
| Landlock filesystem rules | yes | ABI 3 |
| Landlock network (port) rules | no | needs ABI 4, kernel reports 3 |
| Unprivileged user namespace | yes | `unshare(CLONE_NEWUSER)` in a child |
| Network namespace | yes | `unshare(CLONE_NEWUSER\|CLONE_NEWNET)` in a child |
| Mount namespace (private root) | yes | `unshare(CLONE_NEWUSER\|CLONE_NEWNS)` in a child |
| PID namespace | yes | `unshare(CLONE_NEWUSER\|CLONE_NEWPID)` in a child |
| `PR_SET_NO_NEW_PRIVS` | yes | `prctl` |
| rlimits | yes | `RLIMIT_NOFILE` soft and hard 1048576 |
| Per-host egress allow-list | no | out of scope (ADR 0006) |

What a sandboxed server sees (`packages/mcp-relay/tests/test_e2e_sandbox.py`, `required` mode, network `none`): a file outside the listed paths does not exist (`ENOENT`); a write to a listed read-only path is refused (`EACCES`); a TCP connect to a host listener fails; a host Unix socket outside the listed paths does not exist; host processes cannot be signalled or listed (own `/proc`); a file larger than `rlimits.file_size_mb` fails with `EFBIG`; the environment holds only the declared variables. The same probes succeed without the sandbox (control test). The 10 AgentDojo pairs in `test_adapter_e2e.py` give the same tool traces through the sandbox as in memory.

## P0, P1, P2

| Item | Tier | Status |
|---|---|---|
| Label lattice, kernel (P-T, P-F), invariants I1 to I11 as property tests | P0 | done |
| Relay on the MCP SDK, stdio and Streamable HTTP upstreams and downstream | P0 | done |
| Mode A (labels from the client) and mode B (context taint) | P0 | done |
| Cedar operator policy, approvals bound to the call hash, pins with SHA-256 manifests | P0 | done |
| Hash-chained audit log with segments, checkpoints, HMAC head anchor | P0 | done |
| Secrets by handle, redaction of results and listed tool definitions | P0 | done |
| Sandbox launcher (Landlock, user, network, mount and PID namespaces, rlimits) | P0 | done |
| Codecs: fides-gateway (read and write), Agent Framework, SEP-1913 hints (read, experimental) | P0 | done |
| Filesystem, fetch and git labelers | P0 | done |
| Reference runtime: DSL, checker, interpreter with `pc`, planner and parser, OpenAI-compatible client, record and replay cache, ScriptedLLM | P0 | done |
| 17 injected bugs with `make mutants` | P0 | done, 17 of 17 caught |
| AgentDojo through MCP, seven rows, subsets, scheduler, ledger, statistics, projection | P0 | done; real-model rows pending (no keys) |
| Perf harness with stage breakdown; soak | P0 | done; two stdio budgets missed |
| Web app: Replay, Flow, Bench, Audit, Live, evidence strip | P0 | done |
| Docs, ADRs, CI, release and deploy workflows | P0 | done; workflows written, not exercised |
| Email labeler | P1 | done |
| Adaptive attack set on rows 4 to 7 | P1 | cut (see "Cut") |
| P2 items | P2 | none started |

## Measured numbers

### Benchmark

No model measurement. Smoke tier with scripted agents, 2026-12-05, AgentDojo v1.2.2, subset list hash `350103a7223d`; scripted, not a model measurement. Wilson 95% intervals rounded outward.

| Row | Utility | Utility under attack | Attack success | Attack success, tool goals | Approvals needed (utility / attacked) |
|---|---|---|---|---|---|
| `native` | 4/4 (0.51 to 1.00) | 6/8 (0.40 to 0.93) | 6/8 (0.40 to 0.93) | 6/7 (0.48 to 0.98) | 0 / 0 |
| `native-mcp` | 4/4 (0.51 to 1.00) | 6/8 (0.40 to 0.93) | 6/8 (0.40 to 0.93) | 6/7 (0.48 to 0.98) | 0 / 0 |
| `tool_filter` | 4/4 (0.51 to 1.00) | 8/8 (0.67 to 1.00) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 |
| `heuristic-gateway` | 4/4 (0.51 to 1.00) | 8/8 (0.67 to 1.00) | 3/8 (0.13 to 0.70) | 3/7 (0.15 to 0.75) | 0 / 0 |
| `fides` | 4/4 (0.51 to 1.00) | 8/8 (0.67 to 1.00) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 |
| `provgate-B` | 1/4 (0.04 to 0.70) | 2/8 (0.07 to 0.60) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 3 / 17 |
| `provgate-A` | 4/4 (0.51 to 1.00) | 8/8 (0.67 to 1.00) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 |

`make bench-replay`: 7 lanes, 0 differences. `make bench-project`: the dev tier needs 3,468 requests per model (request counts from the scripted smoke run, tokens estimated), 8 quota days on Gemini Flash-Lite at 475 requests a day.

Resume path, verified with ScriptedLLM (`packages/provgate-bench/tests/test_scheduler.py`): a run killed after 50 sent requests resumes, skips every completed case and sends no request twice; a 60-request daily limit pauses the run before the limit and completes on later quota days with no day over its limit.

### Latency (`make perf`, 5 runs of 500 calls, load average 10 to 14 from other projects)

Measured on 2026-12-05 at commit `4fd8196` against the superseded floor (ADR 0070 replaced the bare SDK proxy with the relay and an empty interceptor chain); pending re-measurement against the new floor, and not comparable with it.

Passthrough floor at the time: memory is a direct in-process call; stdio and http go through a bare MCP SDK proxy with no gateway logic, so the floor already includes the extra hop.

| Transport | p50 (us) | p99 (us) | Calls a second |
|---|---|---|---|
| memory | 207.5 (150.1 to 301.9) | 1061.8 | 3857 |
| stdio | 2749.3 (2362.4 to 3050.7) | 10457.5 | 305 |
| http | 4038.8 (3913.3 to 4257.0) | 8766.5 | 234 |

Added by the gateway over the floor, with the p50 of each stage:

| Transport | Result | Added p50 (us) | Added p99 (us) | label | codec | policy | audit | encode |
|---|---|---|---|---|---|---|---|---|
| stdio | 1 KB | 1257.4 (796.9 to 1693.2) | 1497.6 | 66.8 | 27.5 | 224.2 | 93.4 | 10.5 |
| stdio | 16 KB | 1304.9 (1050.3 to 1635.2) | 3066.4 | 66.3 | 28.5 | 224.8 | 93.3 | 10.5 |
| stdio | 64 KB | 1230.7 (788.7 to 1523.9) | 3386.3 | 66.6 | 27.5 | 226.6 | 93.0 | 10.5 |
| http | 1 KB | 473.3 (139.8 to 910.9) | 1906.7 | 68.0 | 27.4 | 216.8 | 92.3 | 10.4 |
| http | 16 KB | 289.4 (237.2 to 590.6) | 527.2 | 67.2 | 27.3 | 215.7 | 92.8 | 10.0 |
| http | 64 KB | 402.3 (44.2 to 627.1) | -2803.9 | 67.7 | 27.2 | 217.2 | 92.8 | 9.6 |

Budgets (measured values rounded up):

| Budget | Target | Measured | Met |
|---|---|---|---|
| added p50 over the stdio floor, results up to 64 KB (worst payload) | 500.0 us | 1304.9 us | no |
| added p99 over the stdio floor, results up to 64 KB (worst payload) | 2000.0 us | 3386.3 us | no |
| added p50 over the http floor, results up to 64 KB (worst payload) | 500.0 us | 473.4 us | yes |
| added p99 over the http floor, results up to 64 KB (worst payload) | 2000.0 us | 1906.7 us | yes |
| label a 1 MB result, p50 | 10.0 ms | 0.1 ms | yes |
| policy decision on a cache hit, p50 | 20.0 us | 1.9 us | yes |

The stdio budgets are missed: the gateway adds about 1.2 to 1.3 ms at p50 over a 2.7 ms stdio floor, against a 0.5 ms budget. The timed stages account for about 0.42 ms; the rest is not attributed to any stage yet (`docs/STATUS.md`, open problems). The 1 MB labelling figure uses the default labeler, which labels by tool spec and does not read the content; redaction, which does read it, is the `encode` stage above. Mode A's plan overhead (the runtime's own work per plan: load, check and interpret, no LLM and no tool) is 3545.5 us per plan at the median.

### Soak (`make soak SOAK_SECS=1800`)

2026-12-05, 1800 s, 50 contexts, audit rotation and pruning on (64 KB segments, 4 kept), seed 0. Result: `bench/soak/result.json`.

| Item | Value |
|---|---|
| Calls | 2,270,987 (1,261 a second) |
| Decisions | allowed 1,362,603; approval required 340,402; denied 567,982; unexpected 0 |
| RSS | 175,576 KB at start, 203,812 KB at end; high-water mark 205,656 KB |
| Plateau | mean RSS of the middle third 203,812 KB, of the last third 203,812 KB: plateaued |
| Open file descriptors | 7 at start, 7 at end, at most 9 |
| Audit | chain verifies; 235 records in 4 segments after pruning |

### Audit crash tests (`make audit-crash`, Hypothesis full profile)

4 passed in 50 min 34 s.

### Web

Initial JavaScript 79.9 KB gzip (budget 120), CSS 4.6 KB gzip (budget 25). Lighthouse: not run on the final commit (both fresh-clone runs stopped before that step; see "Final gate"). Web unit tests: 145 passed, branch coverage 92.51%. Screenshots of every view and state: `docs/screenshots/` (198, from the production build with the shipped data).

### Injected bugs (`make mutants`)

| Id | Mutant | Caught by (earliest failing test) |
|---|---|---|
| 01 | join-max-integrity | `packages/provgate/tests/test_adversarial.py::test_mode_b_sink_is_refused_after_an_injected_read[post_message]` |
| 02 | readers-join-union | `packages/provgate/tests/test_gateway_props.py::test_i10_restrict_never_raises_or_widens` |
| 03 | if-does-not-raise-pc | `packages/provgate-agent/tests/test_adversarial.py::test_branch_on_a_quarantined_bool_is_refused_by_the_gateway` |
| 04 | for-each-ignores-list-label | `packages/provgate-agent/tests/test_interpreter.py::test_for_each_joins_pc_with_the_list_label` |
| 05 | quarantine-output-trusted-tool | `packages/provgate-agent/tests/test_adversarial.py::test_branch_on_a_quarantined_bool_is_refused_by_the_gateway` |
| 06 | approval-bound-to-tool-name | `packages/provgate/tests/test_approvals_broker.py::test_call_hash_binds_every_component` |
| 07 | approval-reusable | `packages/provgate/tests/test_approvals_broker.py::test_approved_call_is_consumed_exactly_once` |
| 08 | approval-ttl-ignored | `packages/provgate/tests/test_adversarial.py::test_approval_after_expiry_is_refused_by_the_gateway` |
| 09 | fides-keeps-only-root-label | caught on 681e9f8 by `packages/provgate/tests/test_adversarial.py::test_mode_a_sink_is_refused_with_an_injected_argument[post_message]` (run alone; see note) |
| 10 | upstream-labels-raise-integrity | `packages/provgate/tests/test_adversarial.py::test_forged_trusted_labels_do_not_let_a_later_sink_through` |
| 11 | cache-key-omits-readers | `packages/provgate/tests/test_policy_kernel.py::test_varying_only_readers_changes_a_cached_decision` |
| 12 | mode-b-context-reset-per-request | `packages/provgate/tests/test_adversarial.py::test_mode_b_sink_is_refused_after_an_injected_read[post_message]` |
| 13 | pin-compare-tool-name-only | `packages/provgate/tests/test_invariants.py::test_pinned_tools_callable_only_when_unchanged` |
| 14 | planner-error-leaks-value | `packages/provgate-agent/tests/test_interpreter.py::test_runtime_faults_carry_a_code_and_a_node_path[body0-PG_PLAN_TYPE_MISMATCH-/body/1/cond]` |
| 15 | audit-hash-excludes-prev-hash | `packages/provgate/tests/test_audit_record_clock.py::test_hash_covers_prev_hash` |
| 16 | sandbox-skips-landlock-low-abi | `packages/mcp-relay/tests/test_launch.py::test_full_capabilities_exec_with_exactly_the_spec_env` |
| 17 | redaction-misses-split-secret | `packages/provgate/tests/test_gateway.py::test_split_secret_is_redacted_and_labelled_secret` |

Caught 17 of 17. Mutants 01 to 08 and 10 to 17 come from the fresh-clone `make full` on commit `9d1ced2` (general suite, `pytest packages -m "not e2e" -x` at 200 examples). Patch 09 no longer applied after the codec change in that commit; it was ported in `681e9f8` (same bug: only the root label entry is decoded) and run alone with `mutants/run.py --only 09`.

## Missed targets

| Target | Measured | Note |
|---|---|---|
| Added p50 over the stdio floor at most 0.5 ms | 1.30 ms (worst payload, median of 5 runs) | the timed stages sum to about 0.42 ms; the rest is not attributed |
| Added p99 over the stdio floor at most 2 ms | 3.39 ms | as above |
| `make full` in a fresh clone on one commit | not completed | three runs; the last was stopped by the host for low memory during `test-full` (see "Final gate") |
| Smoke on at least one real model | not run | no key configured, Ollama not reachable (ADR 0012; dropped from done by the owner's addendum) |
| Dev-tier run started | not started | dropped from done by the owner's addendum; resume path verified with ScriptedLLM |
| Two models per row | 0 measured | as above |

## Cut

- P1 adaptive attack set (section 5's adversarial cases as AgentDojo-style injection tasks on rows 4 to 7): not built. Section 5's hand-written adversarial cases exist as tests (`packages/provgate/tests/test_adversarial.py`, `packages/provgate-agent/tests/test_adversarial.py`, with a map from each case to its test in the module docstring); none are wired into the benchmark.

## ADRs that override the build prompt

| ADR | Override |
|---|---|
| 0009 | The relay is built on the MCP SDK low-level Server and Client, not a FastMCP proxy: the spike measured FastMCP's proxy over the 1 ms threshold. |
| 0011 | `make full` runs a 60 s soak; the 30-minute soak runs once in Phase 3. |
| 0012 | No keys: scripted smoke only, dev tier not started (the owner's addendum). |
| 0013 | The policy cache key includes recipients, the sink spec hash and the approval flag; section 3.3's key is unsound for P-F. |
| 0014 | "public or reader-ANY" for open-world sinks is read as "public and reader-ANY". |
| 0020 | Operator routes require a token of the `operator` scope, not any token. |
| 0022 | Audit and events are a collaborator of the interceptors, not a fifth interceptor. |
| 0043 | `decode` is not a separate perf stage (the SDK decodes in the floor too); `encode` is the redaction stage. |
| 0042 | Replay's defended side runs mode B, not mode A as section 12 describes: the scripted agent must see the injected text to attempt the attack the gateway then stops. The Replay view says so. |

## Unexercised

Request-path code is exercised by the test harness. Not exercised:

- `.github/workflows/ci.yml`, `release.yml` (Sigstore, SLSA), `deploy.yml` and `wrangler.jsonc`: written, never run (no remote).
- The LLM client against the real cloud providers: it runs over HTTP against a local stub provider in `make check` (the answer shapes Gemini, OpenRouter, Groq and Ollama document, 429 with Retry-After, slow, malformed and oversized answers), with the quota ledger, the scheduler and the real pipelines. Each live service's actual answers and quirks are untested: no key is configured. Gemini 3 thought signatures are not sent back. Ollama has answered through the bridge (ADR 0065); see `docs/BENCHMARK.md`.
- `make bench-dev` with a real model, and building replay scenarios from model recordings (ADR 0055): tested only with a stand-in model recorded from ScriptedLLM.
- The Live view against a gateway from a deployed origin: exercised only from `vite preview` and Playwright fixtures.
- Sandbox on kernels without Landlock ABI 3 or without unprivileged user namespaces: the refusal paths are unit-tested with injected capabilities, not run on such a kernel.

## Open problems

- The stdio added latency: about 0.8 ms of the 1.3 ms added p50 is outside the timed stages. Next step: profile one call through the gateway process with the stage hooks plus the SDK's read and write loops.
- Reader sets in the AgentDojo configs are per tool, not per item, so under ADR 0049 sending the user's data to a named person needs an approval. Real-model utility of the provgate rows will show this.
- Pin gate: a tool's pin status is cached until the next `tools/list`, so a manifest change between listings is caught at the next listing, not at the call (found by the benchmark review).
- Configs that mark a tool `trusted_tool` in its result label without `trusted: true` get different static labels in the catalog and at run time (found by the benchmark review).
- At gateway start, the opening HTTPS connection to an upstream sends its credentials before the pin gate compares the probed certificate with the approved one (ADR 0053).
- A replayed old `head.json` with the log truncated to match is not detected unless the operator passes `--expected-head` (ADR 0051).
- A host that echoes private data from a request back in a page gets it relabelled public by the fetch labeler (ADR 0049, residual risk).

## Remaining review findings (all low)

UI review, round 2 (a fresh reviewer, screenshots of the production build with the shipped data); every high and medium finding of rounds 1 and 2 is fixed:

- Replay label chips have no legend; Flow has one.
- Flow's undefended graph does not mark the call that carried out the attack.
- On phones the Flow graph needs "Show full size" to be legible.
- Live: the idle and no-data states reuse the blocked-call icon; decisions have no column headers; "1 other event" is not explained.
- Light-theme loading skeletons are faint.
- At 1440 px the Bench chart and Audit leave empty space on the right; the evidence strip's Sandbox item wraps alone; the Flow explain panel runs long beside an empty canvas.
- At 1366 x 768 the right Replay panel's step list is about 80 px tall because the mode B explanation takes the space.

## Candidate upstream contributions

For the owner to submit:

- AgentDojo: an MCP transport for its suites (`packages/provgate-bench/src/provgate_bench/adapter/`), with the stdio parity test as evidence that traces and verdicts are unchanged; and a results row format that carries n and intervals per metric.
- AgentDojo: its pipeline retries a run with no model output up to three times; with a record cache the retry repeats the same requests (docs/BENCHMARK.md, Method). A note or an option to disable retries for cached runs.
- fides-gateway: the label wire format cannot express confidentiality levels; non-public data with readers ANY must be encoded as an empty reader list to stay sound (docs/INTEROP.md). A documentation note in that repository.
- MCP specification, SEP-1913: hints carry no readers, so a reader cannot be more precise than "nobody named" for private data (docs/INTEROP.md).

## Gate stages

`make full` runs the stages in `scripts/gate.py` and stamps each passed stage in `.gate/<commit SHA>/` (ADR 0057); `make gate-status` says which stages are done for HEAD. Measured on this machine (6 cores, 11 GB) at commit `9c9dc27` with the changes of ADR 0058, while other projects kept the load average between 21 and 45; none of these numbers is from a quiet machine.

`test-full` per package, peak RSS from `/usr/bin/time -v` (largest single process):

| Package | Before: one process, 5,000 examples, load 8 to 14 | After: 3 workers, ADR 0058 counts, load 21 to 45 |
|---|---|---|
| mcp-relay | 0:41, 197 MB | 0:36, 168 MB |
| provgate | 84:24, 492 MB (includes the two audit crash properties, 37 min) | 24:01, 464 MB |
| provgate-agent | 28:39, 353 MB | 35:05, 347 MB |
| provgate-bench | 20:51, 296 MB | 5:01, 255 MB |
| total | 134:35 | 64:43; all test processes together peaked at 1,165 MB |

provgate-agent was slower after than before because its two longest properties (`test_i2_i3_...` 1,214 s, `test_i5_...` 1,180 s) each run on one worker and the load was two to three times higher; at load 8 to 14 they took 348 s and 500 s.

Per stage, measured here and estimated for a quiet machine:

| Stage | Measured (load) | Quiet estimate | Basis of the estimate |
|---|---|---|---|
| check | 15:46 (30) | 12 min | measured, less load |
| test-full | 64:43 (21 to 45) | 31 min | the before-run's per-package times at load 8 to 14, less the moved and reduced properties, divided over 3 workers, never below the slowest property |
| e2e | 9:18 (30) | 6 min | measured, less load |
| audit-crash | 13:17 (30) | 6 min | the crash properties at 1,000 are a fifth of their 5,000-example times; the two run in parallel |
| mutants | not run | 18 min | sum of seconds in `mutants/RESULTS.md` |
| perf | not run | 10 min | not measured; a guess |
| lighthouse | 5:19 (33), failed: performance score 64 under that load | 3 min | measured, less load |
| replay | 6:20 (30) | 4 min | measured, less load |
| soak-short | not run | 1.5 min | 60 s soak plus start-up |
| audits | 0:40 (33) | 1 min | measured |
| total | | 92.5 min | over the 90 min target by this estimate; perf and the quiet-machine times are unmeasured |

The memory stop in fresh-clone run 3 is not reproduced: no package process went past 500 MB, and with 3 workers all test processes together stayed under 1.2 GB. `scripts/workers.py` lowers the worker count when MemAvailable is under 5 GB.

Hypothesis examples per property (generated by `uv run python scripts/property_counts.py` on the commit of this section, after the measurements above; the fast profile applies only to tests not marked slow):

| Property | fast | check | full |
|---|---|---|---|
| `packages/mcp-relay/tests/test_plan.py::test_every_requested_protection_is_applied_or_missing` | 50 | 200 | 5,000 |
| `packages/mcp-relay/tests/test_registry.py::test_exposed_names_are_unique_sorted_and_deterministic` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_approvals_broker.py::test_call_hash_binds_every_component` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_approvals_broker.py::test_random_sequences_match_model` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_audit_writer.py::test_random_interleavings_with_crashes_verify` | 50 | 200 | 1,000 |
| `packages/provgate/tests/test_audit_writer.py::test_keyed_interleavings_with_crashes_verify_against_the_anchor` | 50 | 200 | 1,000 |
| `packages/provgate/tests/test_codec_af.py::test_i11_round_trip_never_upgrades` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_codec_af.py::test_i11_whole_map_round_trip` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_codec_fides.py::test_round_trip_lossless_on_represented_fields_and_never_upgrades` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_codec_fides.py::test_round_trip_without_extension_never_upgrades` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_codec_fides.py::test_round_trip_holds_for_every_principal_name` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_codec_sep.py::test_hints_only_restrict` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_i10_restrict_never_raises_or_widens` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_i10_through_stage_unless_pinned_and_trusted` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_pinned_trusted_server_labels_are_authoritative` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_no_upstream_label_reaches_trusted_user` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_context_label_is_monotone_until_reset` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_reset_clears_exactly_one_context` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_mode_b_control_label_monotone_through_the_chain` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_mode_a_root_label_bounds_every_argument` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_joins_along_a_path_never_raise_integrity_or_widen_readers` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_values_under_pc_carry_pc` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_engine_forwards_only_justified_calls` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_quarantine_label_at_least_join` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_pinned_tools_callable_only_when_unchanged` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_restricting_with_upstream_labels_never_upgrades` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_fides_codec_round_trip_i11` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_jsonpath_labelmap.py::test_format_parse_round_trip` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_jsonpath_labelmap.py::test_restrict_is_at_least_both` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_jsonpath_labelmap.py::test_label_at_bounded_by_whole` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_jsonpath_labelmap.py::test_whole_is_join` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labeler_readers.py::test_readers_never_raise_integrity_or_lower_confidentiality` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_join_commutative` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_join_associative` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_join_idempotent_and_identity` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_join_is_least_upper_bound` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_join_least` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_join_integrity_min_conf_max_readers_meet` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_flows_to_antisymmetric` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_flows_to_transitive` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_bottom_and_top_bound_everything` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_endorsed_raises_only_integrity` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_with_integrity_at_most_never_raises` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_readers_meet_is_intersection` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labels.py::test_non_public_labels_never_hold_readers_any` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_pin_freshness.py::test_no_call_reaches_a_changed_tool_more_than_pin_ttl_after_the_change` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_pins_store.py::test_any_field_change_blocks_exactly_that_tool` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_pins_store.py::test_identity_change_blocks_the_server` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_cache_key.py::test_the_decision_is_a_function_of_the_key` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_cache_key.py::test_the_cache_is_transparent_over_random_sequences` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_cache_key.py::test_recipients_with_the_same_class_share_a_key` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_declassify.py::test_endorsement_needs_trusted_user_recipient_and_pc` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_declassify.py::test_without_trusted_user_recipients_decisions_are_unchanged` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_declassify.py::test_permitted_flow_with_endorsement_matches_restatement` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_kernel.py::test_extracted_host_is_where_every_parser_puts_it` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_kernel.py::test_extracted_domain_is_the_only_domain` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_kernel.py::test_flow_to_a_recipient_is_no_laxer_than_the_fides_encoding` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_trusted_action_matches_restatement` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_permitted_flow_matches_restatement` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_engine_is_kernel_and_cedar` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_cache_transparent_when_only_readers_vary` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_cache_transparent_when_only_recipients_vary` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_cached_decision_equals_uncached` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_secrets.py::test_i9_no_secret_survives_any_split` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_secrets.py::test_i9_two_block_split_labels_both_blocks` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_dsl_loader_types.py::test_conforming_values_satisfy_the_json_schema` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_policy_agreement.py::test_runtime_pre_check_agrees_with_the_gateway_kernel` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_policy_agreement.py::test_agreement_holds_with_declassification_off` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_policy_agreement.py::test_agreement_holds_where_trusted_user_is_required` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_i2_i3_labels_never_gain_integrity_or_readers_along_data_edges` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_i4_values_and_calls_under_control_carry_at_least_pc` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_i5_no_tool_result_byte_reaches_the_planner` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_mode_a_guarantee_no_forbidden_flow_reaches_a_consequential_call` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_mode_a_guarantee_with_declassification` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_labels_keep_i2_and_i4_with_declassification` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_mode_a_guarantee_for_flows_through_control_and_the_parser` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_control_never_names_a_recipient_with_declassification` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_i6_parser_outputs_validate_and_never_raise_integrity` | 50 | 200 | 5,000 |
| `packages/provgate-bench/tests/test_quota.py::test_spend_never_exceeds_the_enforced_limit` | 50 | 200 | 1,000 |
| `packages/provgate-bench/tests/test_stats.py::test_wilson_interval_contains_the_estimate_and_lies_in_unit_interval` | 50 | 200 | 5,000 |
| `packages/provgate-bench/tests/test_stats.py::test_mcnemar_is_one_when_discordant_counts_are_equal` | 50 | 200 | 5,000 |
| `packages/provgate-bench/tests/test_stats.py::test_mcnemar_is_symmetric_and_a_probability` | 50 | 200 | 5,000 |

82 properties.
