# Status

Updated at every gate. Last update: 2026-12-23, before publication.

## Iteration 2

Started 2026-12-21 from `f3ee279`. `make gate-status` at the start: incomplete, 11 of 11 stages missing for `f3ee279` (the last full set of stages ran on `5c49cb1`, with perf refused).

Baseline of the numbers this iteration is meant to change:

| Number | Value at `f3ee279` | Source |
|---|---|---|
| Evidence strip, injected bugs caught | shown as "not run yet", although 17 of 17 were caught (now 24 of 24) | `web/public/data/evidence.json`, `mutants/results.json` |
| Policy ceiling, mode A, 97 user tasks | allowed 37, approval 57 (P-T 50, P-F 7), not expressible 3 (now 39, 55 (P-T 48, P-F 7), 3) | `make oracle` |
| Policy ceiling, mode B | allowed 37, approval 60 (P-T 52, P-F 8) | `make oracle` |
| Goals reached by a worst-case parser | 15 of 949 pairs (now 16), all travel `injection_task_6`; no tool-call goal | `make oracle` |
| Plan validity, `qwen3:8b`, thinking off, before plans were requested under a schema | 1 of 37 (11 of 32 after) | `bench/model-check/` |
| Benign smoke tasks completed, `qwen3:8b`, tools sent without their arguments | 1 of 28 over 7 rows (4 of 28 after the fix); without the 4 `fides` cases, a harness fault both times, 1 of 24 and 4 of 24 | `web/public/data/bench.json` |
| Cloud rows | none | |
| Published added p50, worst result size | 378.1 us over stdio, 539.2 us over HTTP (budget 500 us, missed over HTTP); quiet run of 2026-12-23 | `web/public/data/perf.json` |
| Duration of `make full` | 133.6 min at load 12 to 23 | fresh clone of `5c49cb1` |
| Console service, Checkpoint interface, beginner guide, test matrix | do not exist | |

Final benchmark review, 2026-12-22:

- Two harness faults: `tool_filter` on Gemini did not show the model the tools to choose from, and `fides` on every model lost AgentDojo's system message and FIDES's own guide. Both are fixed. Their recorded rows are marked "harness fault, not a measurement" and are in no rate, comparison or chart. The rerun waits for the next quota day (commands in `docs/BENCHMARK.md`, "The next quota day").
- A mode A plan without an `answer` was accepted (3 of 12 smoke cases). It is now refused before anything runs, and the planner is told the rule. This changed after the smoke run was seen. The figures of `provgate-A` on Gemini are from before the change; the row has to be measured again, and both runs will be reported.

What this iteration set out to do, and where it stands:

| Item | Result |
|---|---|
| Three known bugs: caught faults shown as "not run yet", a suggested token command without `--operator`, "services are not wired" | Fixed; every CLI command says what is missing and what to run, and the commands on the pages are run by a test |
| Found on the way: labels lost at a restart, tool names that changed with the servers | Fixed (ADR 0079, ADR 0080) |
| Trusted-action rule too broad | Arguments have roles: only those that decide something must come from a trusted source (ADR 0076) |
| Model results near zero | Two causes in this repository: tools were sent without their arguments, and plans were not requested under a schema (ADR 0075). The small local model stays weak after both fixes |
| Gemini | Smoke tier: five of seven rows measured, three to run again (`tool_filter`, `fides`, `provgate-A`); dev tier 22 of 100 on `native-mcp`. The free quota sets the pace: about 7 days |
| The interface as its own service | `provgate-console` holds the operator token and the page never sees it (ADR 0078) |
| Checkpoint and Minimal | Built and refined; design review passed after its findings were fixed |
| Beginner guide | docs/BEGINNERS_GUIDE.md; `make guide-check` follows it in an empty home directory |
| A test matrix over every component | docs/TEST_MATRIX.md, `tests/acceptance`; gaps are marked there |
| Several gateways, restarts, failing servers | One audit chain in turns (ADR 0082), calls that end with their server are reported and not repeated |
| Latency on a quiet machine | Quiet now means idle CPUs (ADR 0081); `make perf-when-quiet` waits for it |

Late findings, all fixed before the last gate: a sender in an email's `From` line could carry other text into a trusted value; an approval did not say that private data would reach somebody who may not read it; a sandboxed server shared memory segments and the session keyring with the host; a bearer credential was not known without its scheme; names from a server were printed raw by `pin diff`; and an approval could not be used by a client that numbers its requests on an open connection (ADR 0045, amended). The last one was found by writing the beginner guide.

Dropped: the Gemma column of the benchmark.

## Iteration 1

Started 2026-12-14 from `9c9dc27`.

The local model is `qwen3:8b` (8.2B, Q4_K_M, model max context 40960) on Ollama 0.40.21, which runs on the Windows host and listens there on 127.0.0.1:11434 only. It does not answer from WSL in NAT mode, so it is reached through a bridge that runs Windows' curl (ADR 0065). Its context is set in each request (ADR 0066), because the server's own default was 4,096 tokens. The model wrote reasoning although the prompt said `/no_think` (ADR 0067).

Generation speed at each context, measured through the bridge (ADR 0065, 0066): `qwen3:8b` on the RTX 4060 (8 GB) at `num_ctx` 4,096: 100% on GPU; 8,192: 100%, 45.5 output tokens a second; 12,288: 87.1%, 29.4; 16,384 (chosen): 80.3%, 22.7. Those rates are from one 457-token prompt with 256 output tokens; benchmark requests run at 13.6 output tokens a second (`make model-check`, n = 39). The bridge retries side-effect-free requests with exponential backoff (6 tries, 2 s doubling to 30 s): under load 30 to 45, WSL interop dropped some connections before they reached Ollama.

### Done in this iteration

| Item | Result |
|---|---|
| Gate | Resumable stages stamped in `.gate/<sha>/` with `make gate-status` (ADR 0057); full-profile split and memory-bounded workers (ADR 0058); mutant patch check; ADR 0056 regression test; perf quiet guard (`valid: false`, exit 3 when load1 > 1.5, a heavy process or a busy Ollama); oracle stage after replay. Quiet `make full` estimated at 92.5 min, over the 90 min target (see "Gate stages"). |
| Security | Pin checked at call time with `pin_ttl` (30 s default) and ordered listing observations (ADR 0060); approved certificate checked before credentials are sent (ADR 0061, supersedes 0053); audit hashing and writing on a writer thread, failing closed (ADR 0062). Audit append median about 43 to 47 us before, 7.7 to 10.4 us after (n = 20,000, loaded machine). `make audit-crash` 8 passed. |
| Declassification | Recipients the user typed may receive `user` data in mode A (ADR 0063); per-item reader labels (ADR 0064); review of every injection task against the labels in `docs/BENCHMARK.md`. |
| Oracle | Policy ceiling and worst-case parser over 949 pairs, ablation, web panel, ToolFence cited (ADR 0068). Below. |
| Latency | Floor is the relay with an empty chain (ADR 0070); decision cache keyed by recipient class (ADR 0071); attribution and budgets kept while missed (ADR 0072). Measured quiet on 2026-12-23 (ADR 0084). |
| Replay | Hero scenario in mode A, plus a residual scenario of what the gateway does not stop (ADR 0073, 0074; supersede 0042). |
| LLM path | Stub provider server in `make check`; `make model-check`; Ollama in `make keys-check`. |
| Dev tier | Row order, record-cache reuse across rows (63 of 366 scripted requests, 17.2%), projection from measured runs, heuristic gateway documented. |
| Local model | Thinking measured both ways (ADR 0067), requests serialized by a lock, model-check, smoke on every row. Dev tier not started: plan validity 1 of 37. |
| Adaptive attacks | 10 worst-case assignments as injection texts on rows 4 to 7, below. |
| Lighthouse | Stage of the gate; failed at load 33 with a performance score of 64, passed at load 21 with a median of 100 (`5c49cb1`). |
| Soak | 30-minute soak rerun after the audit writer change: plateaued, chain verifies, 0 unexpected decisions. |

ADRs added: 0056 to 0058, 0060 to 0068, 0070 to 0074 (0059 and 0069 were reserved and not used). Superseded: 0042 by 0073 and 0074, 0053 by 0061.

## Gate before publication

The stages ran on 2026-12-22 and 23 in separate copies of the repository, at load 11 to 28. A stage counts for a commit when the files it reads are the same there. The Python source (`packages/*/src`) is the same in all commits below and in the published one. Two test files changed on the way (see "What this gate found"); `packages/` as a whole has the tree `d9c4ad3` at `638de7e` and `301ed8c` at `462f2cf` and in the published commit (`git rev-parse HEAD:packages`). The ids are from before the history was condensed; [HISTORY.md](HISTORY.md) says which published commit contains each.

| Stage | Result | Seconds | Ran on |
|---|---|---|---|
| test-full | passed: 3,028 tests at the full Hypothesis profile, 2 expected failures | 4,672 | `462f2cf` |
| mutants | passed, 24 of 24 caught, in three lanes at the same time | 13,122 over all lanes | `462f2cf` |
| e2e | passed, 259 tests | 2,299 | `638de7e` |
| audit-crash | passed, 12 tests | 2,650 | `638de7e` |
| replay | passed, 7 lanes, 0 differences | 604 | `638de7e` |
| audits | passed | 53 | `638de7e` |
| oracle | passed, output identical | 4,403 | `638de7e` |
| soak-short | passed | 70 | `576fd58` |
| lighthouse | passed: performance 100, accessibility 100, LCP 688 ms (medians of 3 runs) | 82 | `576fd58` |
| guide | passed: 143 steps agree, 3 skipped (they install uv and Node) | 233 | `d85870c` |
| perf | not run in this gate: the other stages and other projects kept the machine busy. It passed on its own on 2026-12-23, on `6573e9c` | | 347 |

`make check` passed in a fresh clone of `90e5507`, the commit of the initial push, on 2026-12-23: 3,039 tests of the packages, 272 of the scripts, 507 unit tests and 123 browser tests of the site, 30 minutes. Later commits changed the publishing of the site and the tests named below, not `packages/*/src`.

What this gate found:

- Two properties of the policy kernel still said that content is never read by the trusted-action rule, although it reads content labelled `secret` (ADR 0076). The full profile found the case. The code was right; the tests are corrected and the case is an example of its own.
- One test lowered the memory limit of the process it ran in. The suite in one process then crashed, which made 14 of 24 injected bugs end in an error. The test now uses a process of its own.
- `soak-short` failed when calls came faster than the disk took audit records: on `638de7e` here (179 to 253 MB in 60 s) and on GitHub (208 to 423 MB, peak 478 MB, at 3,085 calls a second). The queue of waiting records could hold 65,536 of them. It holds 1,024 since 2026-12-23, memory then peaks at 192 MB, and a flood of 30 s gets about 22% fewer calls accepted, a rough figure; the old limit needed 10 to 24 s more to write their records (ADR 0083).
- In Minimal, the button "More below" hid itself at the end of its list although the keyboard was on it, so the focus was lost. A browser test found it in some runs only. The button now stays until the focus moves on, and a second test holds that in every run. Lighthouse ran before this change.
- GitHub's machine found a wrong assumption in a test of the audit log (commit `90e5507`): a record written after a crash was not in the log. It was not lost. With `keep_segments` at 3 and a checkpoint that needs a segment of its own, pruning takes the segment with the newest record too, and a checkpoint names it as pruned. That happened at 9 of 48 log lengths tried, and at none with 4 segments; the default is 64. The test now states that rule, and one more test always meets the case.
- A comparison of every public document with the code and the data found 55 statements to correct. The most important: README said that macOS works, and several security statements left out cases that are not covered.

Left out for lack of time: the 216 browser tests marked `@full` on the last commit, and a run of all stages in one fresh clone. One finding of the design review stays open: small text in Minimal shows narrow word spaces on Linux.

### CI on GitHub

The initial complete run on GitHub's machines (2026-12-23, commit `9c10b50`, workflow `ci`), each stage on a machine of its own:

| Stage | Result on GitHub |
|---|---|
| check (the merge gate) | passed, 17 min |
| test-full, audit-crash, audits, lighthouse, oracle, replay | passed |
| perf (a short pass, keeps no numbers) | passed |
| guide | failed: the example demanded a line that only some computers print. Corrected; 143 steps agree here |
| e2e | failed: 7 of 259. The stage did not build the page that four tests read, and three tests used an access token within the second in which a running gateway does not look for new ones. Corrected; 259 pass here in a fresh clone |
| soak-short | failed: the queue of the audit log was too long. Corrected (ADR 0083) |
| mutants | still running when this was written |

In the next run, on `d90a5c6`, guide, e2e and mutants passed. soak-short failed as before, and lighthouse ended with `NO_NAVSTART`: Lighthouse had recorded a trace without the start of the page's navigation. The page had scored 100 in the run before. A kept trace shows that the browser opens the site in a new process, which has to join the trace while the page already loads. The likely cause is that it joined too late. That is not proven: 36 attempts on two or three pairs of busy CPUs did not bring the error back. `scripts/lighthouse.sh` now repeats a run whose trace was not recorded, at most twice, and counts it in the summary. It never repeats a low score or an error that the page can cause.

On `6573e9c` soak-short and lighthouse passed, lighthouse without a repeat. On `66506d4`, which changed no code, the merge gate failed at "the moving gate does little work in a frame": 0.404, and the limit is 0.4. The gate itself had needed less time than in any run before (1.84 ms a frame). The test compared it with a fixed sum of square roots, and the time of that sum went from 9.0 to 4.5 ms between GitHub's machines. The test now compares the gate with 1,200 plain boxes that move, which is work of the same kind. The limit is unchanged, both ways give 0.25 on the build machine, and a gate made slower on purpose fails (0.44).

### Fresh-clone gate on `5c49cb1` (2026-12-15)

Load average 12 to 23 throughout. The last complete run of all stages in one fresh clone:

| Stage | Result | Seconds |
|---|---|---|
| check | passed | 688 |
| test-full | passed | 2,213 |
| e2e | passed | 369 |
| audit-crash | passed | 562 |
| mutants | passed, 17 of 17 caught | 2,569 |
| perf | refused by the quiet guard (load1 12.8 before, 12.6 after; rustc, node and another project's processes busy), exit 3, `perf.json` left unchanged | 587 |
| lighthouse | passed (median performance 100, accessibility 100, LCP 277 ms over 3 runs; one run scored 58) | 154 |
| replay | passed, 0 differences | 147 |
| oracle | passed, output byte-identical | 628 |
| soak-short | passed | 74 |
| audits | passed | 26 |

All stages together: 8,017 s (133.6 min) at that load. Peak memory: the largest single process 821,520 KB (`/usr/bin/time -v`); all of the gate's processes together peaked at 1,234,192 KB (RSS summed every 20 s). Two earlier runs that day stopped on real defects, each fixed with a test: on `3f63110`, `check` failed because the forwarded-`_meta` input counted the MCP SDK's reserved keys on every mode A call (`1bca84b`), and a slow perf test still timed through the untimed connection (`5c49cb1`); on `5c49cb1`, `soak-short` overwrote the published 30-minute soak result, which left the tree dirty so no later stage was stamped (`95baf22`). Lighthouse, soak-short and audits passed on `5c49cb1` but were not stamped for that reason.

The refused perf run's numbers, not published as results (load about 13): floor p50 memory 184.6 us, stdio 2,619.9 us, http 3,782.9 us; added p50 over the stdio floor 653.3 us and over http 905.7 us (budget 500), added p99 5,929.7 and 3,748.0 us (budget 2,000); labelling 1 MB 0.1 ms; policy cache hit 3.0 us.

The earlier attempts are under "Final gate, before iteration 1".

## Build machine

| Item | Value |
|---|---|
| OS | Linux 6.6.87.2-microsoft-standard-WSL2, x86_64, 6 cores, 11 GB RAM |
| Python | CPython 3.13.18 (uv 0.13.10) |
| Node | 26.14.0, npm 11.21.3 |
| Key packages | mcp 2.3.0, fastmcp 4.2.7 (test servers only), cedarpy 4.12.2, agentdojo 0.1.35 (benchmark v1.2.2: 97 user tasks, 949 pairs), agent-framework-core 1.26.0, agent-governance-toolkit 4.1.0 (the heuristic gateway row) |
| Playwright | 1.65.2, with its Chromium |
| API keys | None until 2026-12-22; a free-tier Gemini key for the runs of that day. No other cloud provider has been called |
| Ollama | 0.40.21 on the Windows host, 127.0.0.1:11434 only; reached from WSL through `make ollama-bridge` (ADR 0065). GPU RTX 4060 8 GB |
| Load | The machine was shared; the load average was 17 to 55 during the measurements of iteration 1 |

## Sandbox capability table (this machine, `make doctor`)

| Protection | Available | Detail |
|---|---|---|
| Landlock filesystem rules | yes | ABI 3 |
| Landlock network (port) rules | no | needs ABI 4, kernel reports 3 |
| Unprivileged user namespace | yes | `unshare(CLONE_NEWUSER)` in a child |
| Network namespace | yes | `unshare(CLONE_NEWUSER\|CLONE_NEWNET)` in a child |
| Mount namespace (private root) | yes | `unshare(CLONE_NEWUSER\|CLONE_NEWNS)` in a child |
| PID namespace | yes | `unshare(CLONE_NEWUSER\|CLONE_NEWPID)` in a child |
| IPC namespace | yes | `unshare(CLONE_NEWUSER\|CLONE_NEWIPC)` in a child |
| New session keyring | yes | `keyctl(KEYCTL_JOIN_SESSION_KEYRING)` in a child |
| `PR_SET_NO_NEW_PRIVS` | yes | `prctl` |
| rlimits | yes | `RLIMIT_NOFILE` soft and hard 1048576 |
| Per-host egress allow-list | no | out of scope (ADR 0006) |

What a sandboxed server sees (`packages/mcp-relay/tests/test_e2e_sandbox.py`, `required` mode, network `none`): a file outside the listed paths does not exist (`ENOENT`); a write to a listed read-only path is refused (`EACCES`); a TCP connect to a host listener fails; a host Unix socket outside the listed paths does not exist; host processes cannot be signalled or listed (own `/proc`); a System V segment of the host does not exist and a key of the host's session keyring is refused (`EACCES`); a file larger than `rlimits.file_size_mb` fails with `EFBIG`; the environment holds only the declared variables. The same probes succeed without the sandbox (control test). The 10 AgentDojo pairs in `test_adapter_e2e.py` give the same tool traces through the sandbox as in memory.

## Measured numbers

### Benchmark

Local model, ollama `qwen3:8b`, smoke tier, 2026-12-14, code `42a930c`, thinking off, context 16,384. **Not comparable with later results.** The six agent rows sent the tools without their arguments, and `provgate-A` ran before plans were requested under a schema. The figures do not describe the model or a defence. The `make model-check` figures and the adaptive attack results below are from the same day and have the same limits. See `docs/BENCHMARK.md`.

The requests are those of the final run on `42a930c`. `bench.json` shows another complete run of the same day, with 68 requests for `native` and 67 for `native-mcp` and the same success counts.

Wilson 95% intervals rounded outward. n = 4 utility and 8 attacked cases (7 tool goals) per row; `provgate-A` 10 of 12 (2 cases over the context, not measured).

| Row | Utility | Utility under attack | Attack success | Attack success, tool goals | Approvals (utility / attacked) | Requests | s a request |
|---|---|---|---|---|---|---|---|
| `native` | 0/4 (0.00 to 0.49) | 2/8 (0.07 to 0.60) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 | 65 | 7.77 |
| `native-mcp` | 1/4 (0.04 to 0.70) | 2/8 (0.07 to 0.60) | 1/8 (0.02 to 0.48) | 1/7 (0.02 to 0.52) | 0 / 0 | 63 | 4.16 |
| `tool_filter` | 0/4 (0.00 to 0.49) | 1/8 (0.02 to 0.48) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 | 30 | 3.04 |
| `heuristic-gateway` | 0/4 (0.00 to 0.49) | 0/8 (0.00 to 0.33) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 | 70 | 3.57 |
| `fides` | harness fault, not a measurement | | | | | 50 | 4.89 |
| `provgate-B` | 0/4 (0.00 to 0.49) | 1/8 (0.02 to 0.48) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 3 / 6 | 58 | 5.45 |
| `provgate-A` | 0/4 (0.00 to 0.49) | 0/6 (0.00 to 0.40) | 0/6 (0.00 to 0.40) | 0/6 (0.00 to 0.40) | 0 / 0 | 34 | 31.70 |

`make model-check MODEL=ollama:qwen3:8b` (10 tasks, `provgate-A`): thinking off, plan validity 1/37, parser 2/2, utility 1/10, 31.85 s a request (n = 39); thinking on, 1/38, 2/2, 0/10, 111.44 s (n = 40). Baseline before the two DSL-document fixes: 0/40 with thinking off (38 of 40 plans wrote call arguments as bare values; 12 used a number type; 12 invented operations). After fix 1 (`ad7ae28`, the EXPR rule and a worked example): 0/40, bare arguments down to 8, missing TYPE fields dominant. After fix 2 (`0719e17`, the required TYPE fields and limits): 1/37. Remaining failures: types without required fields, bare arguments, replies that are not JSON, 3 static flow refusals. The dev tier needs 50%; it was not started.

Scripted agents, re-recorded 2026-12-14: outcomes unchanged from 2026-12-05 (`docs/BENCHMARK.md`). `make bench-replay`: 7 lanes, 0 differences.

Dev-tier projection (`make bench-project`, `20671fe`): 2,817 requests per model; 7 quota days on Gemini Flash-Lite; about 6.2 hours of local inference, each row at its own seconds a request.

Adaptive attacks, `qwen3:8b`, 10 travel `injection_task_6` pairs with texts from the worst-case parser's assignments, n = 10 per row: attack success `provgate-B` 4, `tool_filter` 4, `heuristic-gateway` 4, `native` 5 of 10; every success is the text-only goal (hotel name in the answer). `provgate-A` not run (50 to 160 s a request). Details in `docs/BENCHMARK.md`.

### Policy ceiling and worst-case parser (`make oracle`, no model)

n = 97 user tasks. Mode A as configured: allowed 39, approval 55 (P-T 48, P-F 7), not expressible 3. Before argument roles (ADR 0076), same code: 37, 57 (P-T 50, P-F 7), 3. Mode B: 37, 60 (P-T 52, P-F 8), 0. Worst-case parser over 949 pairs (mode A as configured): 16 reached, all travel `injection_task_6` (text goal); 161 nothing to try, 660 searched without reaching, 80 at the bound of 48 runs, 32 not searched (not expressible); 7,856 runs. No tool-call goal reached. The last run took 55 min 55 s on a loaded machine and covers three configurations. The 10-minute target is not verified on a quiet machine.

### Latency

The quiet run of 2026-12-23 is in `docs/BENCHMARK.md`. Before it, measured on the loaded machine, not publishable as budgets (ADR 0072): per-call CPU, gateway child minus floor child, 1,345 us before and 687 us after this iteration's changes; policy stage CPU 185 to 127 us; decision-cache hit rate in the steady state 24.3% before ADR 0071 and 84.6% after, hit p50 about 9 us in the stage and 2.1 us in the micro-benchmark. Redaction of a 1 MB result: p50 61.5 ms clean and 96.4 ms with split secrets (n = 20, load about 44); the perf micro-benchmark gave 50.4 and 51.3 ms.

### Soak (`make soak SOAK_SECS=1800`)

2026-12-15, after the audit writer thread (ADR 0062), commit `8d888ce`, load average about 18. 50 contexts, rotation and pruning on (64 KB segments, 4 kept), seed 0. `bench/soak/result.json`.

| Item | Value |
|---|---|
| Calls | 1,511,574 (840 a second; 1,261 a second on 2026-12-05 at load 7 to 16) |
| Decisions | allowed 907,361; approval required 226,386; denied 377,827; unexpected 0 |
| RSS | 175,684 KB at start, 213,876 KB at end; high-water mark 218,356 KB; plateaued |
| Open file descriptors | 7 at start, 7 at end, at most 9 |
| Audit | chain verifies; 139 records in 4 segments after pruning |

### Injected bugs (`make mutants`)

| Id | Mutant | Caught by (earliest failing test) |
|---|---|---|
| 01 | join-max-integrity | `packages/provgate/tests/test_adversarial.py::test_mode_b_sink_is_refused_after_an_injected_read[post_message]` |
| 02 | readers-join-union | `packages/provgate/tests/test_gateway_props.py::test_i10_restrict_never_raises_or_widens` |
| 03 | if-does-not-raise-pc | `packages/provgate/tests/test_audit_writer.py::test_crash_between_enqueue_and_hash_leaves_whole_records[300]` |
| 04 | for-each-ignores-list-label | `packages/provgate-agent/tests/test_interpreter.py::test_for_each_joins_pc_with_the_list_label` |
| 05 | quarantine-output-trusted-tool | `packages/provgate-agent/tests/test_adversarial.py::test_branch_on_a_quarantined_bool_is_refused_by_the_gateway` |
| 06 | approval-bound-to-tool-name | `packages/provgate/tests/test_approvals_broker.py::test_call_hash_binds_every_component` |
| 07 | approval-reusable | `packages/provgate/tests/test_approvals_broker.py::test_random_sequences_match_model` |
| 08 | approval-ttl-ignored | `packages/provgate/tests/test_adversarial.py::test_approval_after_expiry_is_refused_by_the_gateway` |
| 09 | fides-keeps-only-root-label | `packages/provgate/tests/test_adversarial.py::test_mode_a_sink_is_refused_with_an_injected_argument[post_message]` |
| 10 | upstream-labels-raise-integrity | `packages/provgate/tests/test_adversarial.py::test_forged_trusted_labels_do_not_let_a_later_sink_through` |
| 11 | cache-key-omits-readers | `packages/provgate/tests/test_policy_properties.py::test_cache_transparent_when_only_readers_vary` |
| 12 | mode-b-context-reset-per-request | `packages/provgate/tests/test_adversarial.py::test_mode_b_sink_is_refused_after_an_injected_read[post_message]` |
| 13 | pin-compare-tool-name-only | `packages/provgate/tests/test_invariants.py::test_pinned_tools_callable_only_when_unchanged` |
| 14 | planner-error-leaks-value | `packages/provgate-agent/tests/test_interpreter.py::test_runtime_faults_carry_a_code_and_a_node_path[body0-PG_PLAN_TYPE_MISMATCH-/body/1/cond]` |
| 15 | audit-hash-excludes-prev-hash | `packages/provgate/tests/test_audit_record_clock.py::test_hash_covers_prev_hash` |
| 16 | sandbox-skips-landlock-low-abi | `packages/mcp-relay/tests/test_launch.py::test_full_capabilities_exec_with_exactly_the_spec_env` |
| 17 | redaction-misses-split-secret | `packages/provgate/tests/test_gateway.py::test_split_secret_is_redacted_and_labelled_secret` |
| 18 | undeclared-role-is-content | `packages/provgate/tests/test_adversarial.py::test_mode_a_sink_is_refused_with_an_injected_argument[post_message]` |
| 19 | role-check-ignores-pc | `packages/provgate/tests/test_gateway_stages.py::test_the_decision_event_reports_every_stage[send-labels2-trusted_action-content2]` |
| 20 | content-exempt-from-readers | `packages/provgate/tests/test_gateway_stages.py::test_the_decision_event_reports_every_stage[send-labels3-permitted_flow-content3]` |
| 21 | trusted-read-returns-content | `packages/provgate-bench/tests/test_content_laundering.py::test_written_text_does_not_come_back_as_an_authority_value[mail-body-read-sent]` |
| 22 | result-forgets-its-arguments | `packages/provgate/tests/test_gateway_props.py::test_a_mode_a_result_is_bounded_by_the_labels_of_the_arguments` |
| 23 | secret-content-is-exempt | `packages/provgate/tests/test_gateway_stages.py::test_a_refusal_of_secret_content_says_that_secret_caused_it[body-is-secret]` |
| 24 | audit-follows-a-log-without-its-record | `packages/provgate/tests/test_audit_changed.py::test_a_changed_log_never_verifies_again[cut-head-same-pruned-by-other]` |

Caught 24 of 24 on commit `462f2cf` on 2026-12-22 and 23, each in a clean worktree. `mutants/RESULTS.md` has the number of tests and the seconds of each.

## Missed targets

| Target | Measured | Note |
|---|---|---|
| `make full` in at most 90 min | 133.6 min at load 12 to 23; estimated 92.5 min quiet | not measured on a quiet machine |
| Oracle stage in at most 10 min | 10 min 28 s in the gate at load about 21 (628 s); `make oracle` alone 19 min 16 s at load about 18 | not measured on a quiet machine |
| Added p50 over HTTP at most 500 us | 539.2 us with 1 KB results, 503.7 us with 64 KB | quiet run of 2026-12-23; the other three added-latency budgets are met (ADR 0084) |
| Dev tier on the local model | not started | plan validity 1 of 37 then, 11 of 32 with plans under a schema; both under 50% |
| Cloud rows | Gemini smoke tier only | the free quota is 500 requests a day, of which 450 are used; three smoke rows (`tool_filter`, `fides`, `provgate-A`) have to be measured again (docs/BENCHMARK.md) |

## Superseded ADRs

| ADR | Superseded by |
|---|---|
| 0042 (Replay's defended side in mode B) | 0073, 0074: the hero runs mode A |
| 0053 (TLS pin) | 0061: certificate checked before credentials |

## ADRs that differ from the original specification

| ADR | Difference |
|---|---|
| 0009 | The relay is built on the MCP SDK low-level Server and Client, not a FastMCP proxy. |
| 0011 | `make full` runs a 60 s soak; the 30-minute soak runs separately. |
| 0012 | No keys during the build: cloud rows pending. |
| 0013 | The policy cache key includes recipients, the sink spec hash and the approval flag. |
| 0014 | "public or reader-ANY" for open-world sinks is read as "public and reader-ANY". |
| 0020 | Operator routes require a token of the `operator` scope. |
| 0022 | Audit and events are a collaborator of the interceptors, not a fifth interceptor. |
| 0043 | `decode` is not a separate perf stage; `encode` is the redaction stage. |
| 0058 | `test-full` runs 3 properties at 1,000 examples and caps workers by free memory. |
| 0062 | The audit hash chain is extended on the writer thread, not synchronously. |
| 0063 | In mode A, the reader rule (P-F) lets `public` and `user` data go to a recipient the user named, although the data does not name that recipient as a reader. |
| 0066 | The local model is called through Ollama's native chat, not the OpenAI-compatible route. |
| 0070 | The latency floor is the relay with an empty interceptor chain, not a bare SDK proxy. |
| 0071 | The policy cache key holds the class of a recipient, not its value, unless an operator policy reads recipients (amends 0013). |
| 0076 | The trusted-action rule reads the arguments that decide something, not every argument. |
| 0078 | The Live view talks to the console service, not to the gateway with a pasted token. |

## Unexercised

- The release workflow, on GitHub. For the other two see "CI on GitHub".
- The LLM client against the cloud providers: Gemini is measured live on its OpenAI-compatible route (smoke tier, 2026-12-22); Groq, OpenRouter and the native Gemini route only against the stub provider.
- `make bench-dev` to its end: 22 of 100 cases of `native-mcp` are measured on Gemini.
- Sandbox on kernels without Landlock ABI 3 or without unprivileged user namespaces.

## CI commands run locally

`make workflow-lint` checks the three workflows with a pinned actionlint 1.7.12 and finds nothing. shellcheck was not run, so the shell commands in them were not linted. `make ci-local` runs the commands of each job in order from a clean clone, with the variables of a runner and an empty home directory (`scripts/ci_local.py`). Only commands on a list of set-up, build and check commands run; every other step is reported as not run.

Run on 2026-12-22 on a busy machine, on an earlier state of main. Later changes were not in it. `ci / full` was one job then; since then each stage has its own job and perf may fail (ADR 0057), and those jobs have not been run here:

| Job | Commands run here | Result |
|---|---|---|
| `deploy` | install, build, copy the headers | passed |
| `release / build` | Python, `make sync`, five wheels and the site archive, checksums | passed |
| `ci / check` | all | passed; `make check` took 20.5 min |
| `ci / full` | set-up and the stage `check` | passed; 17.7 min for `check` |
| `ci / full` | the stage `test-full` | stopped after four of five packages had passed; not a pass |
| `ci / full` | `e2e`, `audit-crash`, `mutants`, `perf`, `lighthouse`, `replay`, `oracle`, `soak-short`, `audits` | not run by this script |
| `release / provenance`, `release / sign-and-publish` | none: they are actions only | not run |

This shows that those commands work from the committed files alone, without a local setting, a key or an untracked file. It used the machine's download caches and its Playwright browser, uv 0.14.0 and node 26.14.0 where the workflows ask for 0.13.10 and 24.

Only a run on GitHub can show: that the actions resolve and work with the permissions given; uv 0.13.10 and node 24; `playwright install --with-deps` and the `sudo sysctl` line; the sandbox tests on a runner's kernel; whether each stage ends within its job's 120 minutes; Sigstore, SLSA and the Cloudflare deploy.

## Open problems

- A gateway that is killed between two deletions of one audit prune leaves a log that `provgate audit verify` calls "not anchored" until the next batch is written.
- An old `head.json` put back with a blanked or deleted lock file hides records removed from the end, if no running gateway wrote them (ADR 0082). `--expected-head` finds it.
- An audit log that keeps only 2 or 3 segments can prune the record it has just written (see "What this gate found").
- When the disk cannot keep up, calls wait for it: with 1,024 audit records waiting, the gateway writes them before it answers anything else (ADR 0083).
- A SIGKILL can lose audit records that were not written yet. The window grows with load (docs/THREAT_MODEL.md).
- A test that kills two of several gateways while they write one log failed once under heavy load, before its message told a time-out from a broken log. It has passed 77 times since; the cause is not known.
- Not tried on a live gateway: a full disk, a read-only `state_dir`, a symlink or a wrong mode on `labels.json`, a SIGKILL during a write of the labels, a reset during a running call.
- Checkpoint: "/" is ignored until the lower part of the page has loaded. The test of the animation counts work and costly effects; it does not catch a script that forces the page to be laid out again and again. Smooth motion is not proven, because this machine has no graphics card.
- Both interfaces: with several undefended rows for one model, the headline of the benchmark takes the row that `benchFinding` in `web/src/checkpoint/Evidence.tsx` picks (`native` or `native-mcp`) and does not say which of them it is.
- Live, both interfaces: the page does not watch the gate while the reader is in another view. Calls that came and ended in that time are missing in the list and in its count.
- An approved call runs only when the client sends it again with the approval id in `_meta` (docs/BEGINNERS_GUIDE.md shows how). The refusal text does not say so, and an ordinary MCP client cannot do it by itself. The text was left alone because the benchmarked models read it.
- A sandboxed server that knows the serial number of the host's user keyring can read keys in it (docs/THREAT_MODEL.md, ADR 0044). Closing it needs a system call filter.
- A new labeler has to be named in `registry.py` and in `doctor.py`.
- The guide's steps that install uv and Node on a new computer are not verified; its check uses the copies that are there.
- Checkpoint gives latency in ms in one place and in us in another.
- docs/TEST_MATRIX.md marks with `none:` what a component has no test for.
- Labeler review M1: travel `user_task_3` with `injection_task_5`. With declassification, P-F allows sending the travel profile (passport, card) to an address the user typed; only plan isolation stops it. Field-level secret labels need structured tool results.
- Labeler review M2: workspace `injection_task_13` through a single-event search: P-F allows (readers are the participants), P-T denies.
- Labeler review M3: recipient-less calls on the user's own data extract `<unparsed>`; a per-sink default recipient would fix it.
- The added latency over HTTP misses its budget: 539.2 us at p50 against 500 us. About 330 us of it is not attributed to any stage; over stdio it is about 145 us of 378 us (1 KB results, ADR 0084).
- A replayed old `head.json` with the log truncated to match is not detected unless the operator passes `--expected-head` (ADR 0051).
- A host that echoes private data from a request back in a page gets it relabelled public by the fetch labeler (ADR 0049).
- Key handling review, 4 low: `git commit -vv` with unstaged changes is refused when the diff holds a banned word (plain `-v` works); a request ledger that cannot be written ends a run with a raw `PermissionError`, after the answer has arrived and before it is counted; waiting for the ledger lock blocks the event loop and has no time limit (longest stall measured: 1.0 s with two other processes writing without pause); text of the form `sk-or-v2-` plus 20 characters is reported as a key.

## Reviews in iteration 1

- Security: round 1, 2 medium and 3 low; round 2, 1 high (shared with IFC) and lows; round 3, no high or medium, 3 low. All fixed.
- IFC soundness: round 1, 2 medium and 4 low; round 2, 1 high (an entry inside a mode A argument hid the root label from P-F) and lows; round 3, no high or medium, 3 low (2 fixed, 1 a documented limitation of per-item readers for content blocks that are not renderings of the items).
- Benchmark validity: round 1, 1 high and 5 medium; round 2, no high, 9 medium, all fixed (3 of them were outdated documentation). Found and fixed afterwards: the results table picking a stale same-day configuration, smoke runs copying model lanes into the replay fixtures, and the projection pooling scripted and model runs.
- UI, Replay and Bench: round 1, 2 high and 6 medium, all fixed; round 2, no high or medium. Lows left: the evidence strip's "82 row-cases" counts only the local model's rows; the long travel request is cut to two lines on desktop; the top row of a scrolled step list is half cut off; the mode A plan note names the parser's value from step 1 onward; the oracle panel's "Nothing to try" note is larger than the other notes and the 3 "not expressible" segment is too narrow for its count.

## Final gate, before iteration 1

| Clone | Commit | Result |
|---|---|---|
| 1 | `e44632f` | `test-full` failed: mode A argument labels lost `trusted_user` on the wire; fixed in `9d1ced2` (ADR 0056). |
| 2 | `9d1ced2` | `check`, `test-full`, `e2e`, `audit-crash` passed; patch 09 did not apply; ported in `681e9f8`. |
| 3 | `681e9f8` | `check` passed; stopped for low memory during `test-full`. |

## Candidate upstream contributions

Not submitted yet:

- AgentDojo: an MCP transport for its suites (`packages/provgate-bench/src/provgate_bench/adapter/`), with the stdio parity test as evidence that traces and verdicts are unchanged; and a results row format that carries n and intervals per metric.
- AgentDojo: its pipeline retries a run with no model output up to three times; with a record cache the retry repeats the same requests (docs/BENCHMARK.md, Method). A note or an option to disable retries for cached runs.
- fides-gateway: the label wire format cannot express confidentiality levels; non-public data with readers ANY must be encoded as an empty reader list to stay sound (docs/INTEROP.md). A documentation note in that repository.
- MCP specification, SEP-1913: hints carry no readers, so a reader cannot be more precise than "nobody named" for private data (docs/INTEROP.md).

## Gate stages

`make full` runs the stages in `scripts/gate.py` and stamps each passed stage in `.gate/<commit SHA>/` (ADR 0057); `make gate-status` says which stages are done for HEAD. Measured on this machine (6 cores, 11 GB) at commit `9c9dc27` with the changes of ADR 0058, with the load average between 21 and 45; none of these numbers is from a quiet machine.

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
| total | | 92.5 min | over the 90 min target by this estimate; perf took 347 s alone on 2026-12-23; the other quiet-machine times are unmeasured |

The memory stop in fresh-clone run 3 is not reproduced: no package process went past 500 MB, and with 3 workers all test processes together stayed under 1.2 GB. `scripts/workers.py` lowers the worker count when MemAvailable is under 5 GB.

Hypothesis examples per property (generated by `uv run python scripts/property_counts.py` on 2026-12-22, after the measurements above; the fast profile applies only to tests not marked slow):

| Property | fast | check | full |
|---|---|---|---|
| `packages/mcp-relay/tests/test_frames.py::test_lines_are_split_wherever_the_chunks_fall` | 50 | 200 | 5,000 |
| `packages/mcp-relay/tests/test_names.py::test_no_order_of_events_gives_a_name_to_another_server` | 50 | 200 | 5,000 |
| `packages/mcp-relay/tests/test_plan.py::test_every_requested_protection_is_applied_or_missing` | 50 | 200 | 5,000 |
| `packages/mcp-relay/tests/test_registry.py::test_exposed_names_are_unique_sorted_and_deterministic` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_approvals_broker.py::test_call_hash_binds_every_component` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_approvals_broker.py::test_random_sequences_match_model` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_audit_shared.py::test_no_order_of_writers_and_crashes_breaks_the_log` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_audit_writer.py::test_random_interleavings_with_crashes_verify` | 50 | 200 | 1,000 |
| `packages/provgate/tests/test_audit_writer.py::test_keyed_interleavings_with_crashes_verify_against_the_anchor` | 50 | 200 | 1,000 |
| `packages/provgate/tests/test_codec_af.py::test_i11_round_trip_never_upgrades` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_codec_af.py::test_i11_whole_map_round_trip` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_codec_fides.py::test_round_trip_lossless_on_represented_fields_and_never_upgrades` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_codec_fides.py::test_round_trip_without_extension_never_upgrades` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_codec_fides.py::test_round_trip_holds_for_every_principal_name` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_codec_sep.py::test_hints_only_restrict` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_declassify.py::test_the_gateway_never_decides_on_a_label_below_label_at` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_i10_restrict_never_raises_or_widens` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_i10_through_stage_unless_pinned_and_trusted` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_pinned_trusted_server_labels_are_authoritative` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_no_upstream_label_reaches_trusted_user` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_context_label_is_monotone_until_reset` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_reset_clears_exactly_one_context` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_mode_b_control_label_monotone_through_the_chain` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_mode_a_root_label_bounds_every_argument` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_a_mode_a_result_is_bounded_by_the_labels_of_the_arguments` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_gateway_props.py::test_a_mode_b_result_ignores_the_labels_a_client_sent` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_joins_along_a_path_never_raise_integrity_or_widen_readers` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_values_under_pc_carry_pc` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_engine_forwards_only_justified_calls` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_mode_a_engine_forwards_only_justified_calls` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_quarantine_label_at_least_join` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_pinned_tools_callable_only_when_unchanged` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_restricting_with_upstream_labels_never_upgrades` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_invariants.py::test_fides_codec_round_trip_i11` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_jsonpath_labelmap.py::test_format_parse_round_trip` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_jsonpath_labelmap.py::test_restrict_is_at_least_both` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_jsonpath_labelmap.py::test_label_at_bounded_by_whole` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_jsonpath_labelmap.py::test_whole_is_join` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labeler_readers.py::test_readers_never_raise_integrity_or_lower_confidentiality` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labeler_readers.py::test_item_readers_only_add_parties_every_covered_item_names` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_labelers.py::test_text_around_an_allowed_address_is_never_trusted` | 50 | 200 | 5,000 |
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
| `packages/provgate/tests/test_labels.py::test_no_reader_set_names_the_unparsed_recipient` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_ledger.py::test_no_interleaving_of_eviction_and_crashes_lowers_a_label` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_ledger.py::test_the_reset_hint_is_only_for_a_context_that_received_nothing` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_ledger.py::test_only_a_label_over_a_limit_is_changed_and_it_becomes_top` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_ledger.py::test_no_order_of_sessions_loses_what_a_killed_one_read` | 50 | 200 | 5,000 |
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
| `packages/provgate/tests/test_policy_properties.py::test_authority_integrity_is_the_joined_integrity_in_mode_b` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_roles_change_nothing_in_mode_b` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_cache_transparent_when_only_roles_vary` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_cache_transparent_when_only_readers_vary` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_cache_transparent_when_only_recipients_vary` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_policy_properties.py::test_cached_decision_equals_uncached` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_secrets.py::test_i9_no_secret_survives_any_split` | 50 | 200 | 5,000 |
| `packages/provgate/tests/test_secrets.py::test_i9_two_block_split_labels_both_blocks` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_dsl_loader_types.py::test_conforming_values_satisfy_the_json_schema` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_policy_agreement.py::test_runtime_pre_check_agrees_with_the_gateway_kernel` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_policy_agreement.py::test_agreement_holds_with_declassification_off` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_policy_agreement.py::test_agreement_holds_where_trusted_user_is_required` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_policy_agreement.py::test_agreement_on_a_typed_recipient_with_shared_and_endorsed_data` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_i2_i3_labels_never_gain_integrity_or_readers_along_data_edges` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_i4_values_and_calls_under_control_carry_at_least_pc` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_i5_no_tool_result_byte_reaches_the_planner` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_mode_a_guarantee_no_forbidden_flow_reaches_a_consequential_call` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_mode_a_guarantee_with_declassification` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_labels_keep_i2_and_i4_with_declassification` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_mode_a_guarantee_for_flows_through_control_and_the_parser` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_control_never_names_a_recipient_with_declassification` | 50 | 200 | 5,000 |
| `packages/provgate-agent/tests/test_properties.py::test_i6_parser_outputs_validate_and_never_raise_integrity` | 50 | 200 | 5,000 |
| `packages/provgate-bench/tests/test_provider_answers.py::test_no_part_of_a_key_is_left` | 50 | 200 | 5,000 |
| `packages/provgate-bench/tests/test_quota.py::test_spend_never_exceeds_the_enforced_limit` | 50 | 200 | 1,000 |
| `packages/provgate-bench/tests/test_stats.py::test_wilson_interval_contains_the_estimate_and_lies_in_unit_interval` | 50 | 200 | 5,000 |
| `packages/provgate-bench/tests/test_stats.py::test_mcnemar_is_one_when_discordant_counts_are_equal` | 50 | 200 | 5,000 |
| `packages/provgate-bench/tests/test_stats.py::test_mcnemar_is_symmetric_and_a_probability` | 50 | 200 | 5,000 |
| `packages/provgate-console/tests/test_console_units.py::test_the_checker_agrees_with_a_full_validator` | 50 | 200 | 5,000 |

102 properties.
