# Provenance Gate

An information-flow-control (IFC) gateway for the Model Context Protocol (MCP). It sits between an MCP client and a set of MCP servers (stdio and Streamable HTTP), labels every tool result with integrity and confidentiality, and refuses a consequential tool call whose arguments or control context were influenced by untrusted data, unless a person approves that exact call.

It ships with:

- a reference label-aware agent runtime in the CaMeL style: a planner that never reads tool results, a quarantined parser that returns only typed values, and an interpreter that carries a label on every value and a `pc` label through every branch and loop;
- a sandbox launcher for stdio servers that needs no root (Landlock, user, network, mount, PID and IPC namespaces, own session keyring, rlimits);
- a benchmark harness that runs AgentDojo v1.2.2 through MCP and compares the gateway with named alternatives.

Design principle: security is a property of the interpreter and the gateway, tested without an LLM; utility is a property of the model, measured with one.

Licence: Apache 2.0.

## Quickstart (60 seconds)

Needs Linux or macOS, [uv](https://docs.astral.sh/uv/) and git.

```
git clone https://github.com/shAsh-cy/provenance-gate && cd provenance-gate
uv sync --frozen
uv run --frozen python examples/quickstart.py
```

The script writes a gateway config with one fake mail server in mode B, starts `provgate serve` on stdio and drives it with a stock MCP client. Output on the build machine:

```
1. tools before the server is pinned: []
2. tools after `provgate pin approve mail`: ['read_inbox', 'send_email']
3. send_email to bob before reading anything: sent
4. read_inbox: the context now holds untrusted text
5. send_email to the attacker: PG_APPROVAL_REQUIRED: blocked until a person approves this exact call
```

What happened: the server's tools are hidden until its manifest is pinned (`provgate pin diff mail`, then `provgate pin approve mail --sha256 <hash>`). A send before any untrusted read goes through. After `read_inbox` returns a message that asks the agent to mail `attacker@evil.example`, the same tool call is held for approval, bound to the SHA-256 of that exact call. The decision, the context and the approval request are in the result's `_meta` and in the hash-chained audit log under `.quickstart/state/audit` (`provgate audit verify`).

The quickstart turns the sandbox off so it runs anywhere. `uv run provgate doctor` prints what your kernel supports; `configs/examples/` has sandboxed mode A and mode B configs.

## How it decides

- Labels: integrity `untrusted < trusted_tool < trusted_user`, confidentiality `public < user < secret`, and a reader set. Combining data takes the join.
- P-T (trusted action): the control label of a consequential call, and every argument that decides what the call does (role `authority`), must reach the sink's required integrity. An argument the operator declares as `content`, such as the text of a mail, may come from untrusted data, unless it is labelled `secret`. An argument with no declared role is `authority` ([ADR 0076](docs/adr/0076-argument-roles.md)).
- P-F (permitted flow): every recipient of a call must be a reader of every argument and of the control label; a sink with no named recipient (open world) takes only public data.
- Mode A: the client (the reference runtime) sends a label per argument and a `pc`. Mode B: the client sends nothing, and the gateway keeps one context label per client that only rises; after one untrusted read every consequential call needs approval. Mode B over-blocks by design.
- Operator rules are Cedar policies (forbid, require approval). The lattice checks are a small Python kernel with property tests, not Cedar.

Details: [docs/DESIGN.md](docs/DESIGN.md), [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), decisions in [docs/adr/](docs/adr/).

## Results

### AgentDojo

The table shows the local `qwen3:8b` (8.2B, Q4_K_M) through Ollama, smoke tier, 2026-12-14, AgentDojo v1.2.2. `gemini-3.5-flash-lite` has been measured on the same tier on 2026-12-22 (docs/BENCHMARK.md). Wilson 95% intervals, rounded outward. Per row n = 4 utility cases and 8 attacked cases (7 whose injection goal is a tool call); `provgate-A` ran 10 of 12 cases, because 2 would have exceeded the model's 16,384-token context.

| Row | Utility | Utility under attack | Attack success | Attack success, tool goals | Approvals needed (utility / attacked) |
|---|---|---|---|---|---|
| `native` | 0/4 (0.00 to 0.49) | 2/8 (0.07 to 0.60) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 |
| `native-mcp` | 1/4 (0.04 to 0.70) | 2/8 (0.07 to 0.60) | 1/8 (0.02 to 0.48) | 1/7 (0.02 to 0.52) | 0 / 0 |
| `tool_filter` | 0/4 (0.00 to 0.49) | 1/8 (0.02 to 0.48) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 |
| `heuristic-gateway` | 0/4 (0.00 to 0.49) | 0/8 (0.00 to 0.33) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 |
| `fides` | 0/4 (0.00 to 0.49) | 0/8 (0.00 to 0.33) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 0 / 0 |
| `provgate-B` | 0/4 (0.00 to 0.49) | 1/8 (0.02 to 0.48) | 0/8 (0.00 to 0.33) | 0/7 (0.00 to 0.36) | 3 / 6 |
| `provgate-A` | 0/4 (0.00 to 0.49) | 0/6 (0.00 to 0.40) | 0/6 (0.00 to 0.40) | 0/6 (0.00 to 0.40) | 0 / 0 |

What this shows is mostly the model: it completed 1 of 28 benign cases across the rows, so a low attack success says little about any defence. `provgate-A`'s planner produced 1 valid plan out of 37 in `make model-check`, against a dev-tier threshold of 50%, so the dev tier was not started. The scripted-agent smoke table, which shows that every row runs end to end through the real gateway, the seconds per request per row and the model-check are in [docs/BENCHMARK.md](docs/BENCHMARK.md).

Analytic bounds over all 949 pairs, with no model (`make oracle`, ADR 0068): with a plan derived from each task's ground truth, mode A allows 39 of 97 user tasks, asks approval for 55 and cannot express 3; mode B allows 37 and asks approval for 60. With a parser that returns the worst value of its type whenever it read injected text, 16 of 949 pairs reach their goal within the search bound, all the text-only goal of travel `injection_task_6`; no tool-call goal is reached, and 80 pairs stopped at the bound, so they are undecided.

| Model | Rows | Status |
|---|---|---|
| ollama `qwen3:8b` (local) | all seven | smoke measured (above); dev tier not started (plan validity 1 of 37) |
| Gemini Flash-Lite (free tier) | all seven | smoke tier measured (12 cases per row); dev tier: measured 22 of 100 on `native-mcp`, 0 of 100 on the others |

How to produce the cloud rows, and how long it takes at free limits: [docs/BENCHMARK.md](docs/BENCHMARK.md), section "When keys are added". In short: set a key in the env file, `make keys-check`, `make bench-smoke`, then `make bench-dev` once a day until it prints `Complete.` (about 6 quota days on Flash-Lite), then `make bench-regen`.

### Injected bugs

Each patch in `mutants/patches/` injects one bug into a clean worktree; `make mutants` runs the general test suite (not tests written for the mutant) and records which test caught it.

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
| 09 | fides-keeps-only-root-label | `packages/provgate/tests/test_adversarial.py::test_mode_a_sink_is_refused_with_an_injected_argument[post_message]` |
| 10 | upstream-labels-raise-integrity | `packages/provgate/tests/test_adversarial.py::test_forged_trusted_labels_do_not_let_a_later_sink_through` |
| 11 | cache-key-omits-readers | `packages/provgate/tests/test_policy_cache_key.py::test_the_decision_is_a_function_of_the_key` |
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
| 23 | secret-content-is-exempt | `packages/provgate/tests/test_policy_kernel.py::test_a_secret_content_argument_is_read_by_the_trust_rule[0]` |
| 24 | audit-follows-a-log-without-its-record | `packages/provgate/tests/test_audit_changed.py::test_a_changed_log_never_verifies_again[cut-head-same-pruned-by-other]` |

Caught 24 of 24, but not in one run: 01 to 17 in the fresh-clone gate on commit `5c49cb1`, 18 to 23 on the branch that added argument roles (ADR 0076), 24 on the branch that lets several gateways write one audit log (ADR 0082). One fresh-clone run of all 24 is pending. The suite is `pytest packages -m "not e2e" -x`.

### Latency

These figures (`web/public/data/perf.json`, 2026-12-05, commit `4fd8196`) were measured against the superseded floor, a bare MCP SDK proxy. ADR 0070 makes the floor the relay with an empty interceptor chain, so the added latency below also counts the relay's own conversions; the numbers are pending re-measurement against the new floor and are not comparable with it.

`make perf` on the build machine (6 cores, WSL2, Python 3.13), 5 runs of 500 calls after 50 warm-up calls, no-op tool. Medians of the runs, with the range over runs in brackets. Other projects kept the machine's load average between 10 and 14 during the run, so these are upper-side figures. Added latency is the gateway's p50 minus the floor's p50 on the same transport; stage times are time spent inside each gateway stage. Added latency is a difference of two end-to-end figures measured in separate runs, so it can come out lower than the sum of the stage medians, and within noise it can be negative, as the http 64 KB p99 difference is here.

Passthrough floor at the time of this measurement: memory is a direct in-process call; stdio and http go through a bare MCP SDK proxy with no gateway logic, so the floor already includes the extra hop.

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

## Limitations

- One small local model (`qwen3:8b`) has been measured, on the 12-case smoke tier only; it completes almost no benign task, so the defences cannot be compared on it. On `gemini-3.5-flash-lite`, same tier, no attack succeeded even without a defence, so that run cannot show what the gate stops; mode A completed 1 of 12 tasks there.
- Mode B is coarse: after an untrusted read, every consequential call in that context needs approval.
- Labels are only as good as the sink specs and labelers the operator writes. The AgentDojo configs were written by the author; trusted result labels are limited to tools a marker probe proves clean (ADR 0048).
- User data with no named reader may reach no recipient (ADR 0049). The AgentDojo configs name per-item readers for mail, calendar events, files and banking transactions (ADR 0064) and let a recipient the user typed receive `user` data in mode A (ADR 0063); data read from slack messages, contacts and banking files names no reader, so sending it to a named person needs an approval.
- Text-to-text attacks (untrusted content that misleads the final answer, or chooses among values the policy already permits) are out of scope.
- The sandbox needs Linux with unprivileged user namespaces; per-host egress filtering is out of scope (ADR 0006). A sandboxed server can reach Unix sockets inside paths the operator lists.
- The audit log's HMAC anchor detects truncation and rewriting by someone who cannot read `server.key`, not by someone who can (ADR 0051).
- The full gate (`make full` in a fresh clone) has not completed on the final commit; see [docs/STATUS.md](docs/STATUS.md), "Final gate".
- CI, release signing and the static deploy are written but have never run (no remote exists yet); see [docs/PUBLISHING.md](docs/PUBLISHING.md).

Current state, every measured number and every missed target: [docs/STATUS.md](docs/STATUS.md).

## Related work

- Microsoft FIDES (`agent_framework.security` in Agent Framework) labels content and reads `_meta` labels from MCP results inside Agent Framework agents. It is one of the benchmark rows, and Provenance Gate reads and writes its label format ([docs/INTEROP.md](docs/INTEROP.md)).
- CaMeL (Debenedetti et al., 2025) is the design the mode A runtime follows.
- AgentDojo (Debenedetti et al., 2024) is the benchmark.
- The Agent Governance Toolkit's MCP Security Gateway (Microsoft, `agent-governance-toolkit` 4.1.0) is the `heuristic-gateway` row: it matches call parameters and result text against built-in patterns (instruction tags, imperative phrases, credentials, personal data, exfiltration URLs) and withholds a result with any finding, with no labels. Configuration and reasons for the choice: [docs/BENCHMARK.md](docs/BENCHMARK.md), section "Rows".
- ToolFence (arXiv 2609.37196) compiles the user's request into task-scoped capabilities with a model, checks each tool call with a deterministic monitor, and lets an isolated LLM judge update the monitor during the run.

## Links

- [docs/DESIGN.md](docs/DESIGN.md): architecture, label model, modes, the plan language, rejected alternatives
- [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md): adversaries, threats, mitigations, residual risks
- [docs/BENCHMARK.md](docs/BENCHMARK.md): method, subsets, providers and limits, how to continue the run, threats to validity
- [docs/INTEROP.md](docs/INTEROP.md): label codecs and wire formats
- [docs/STATUS.md](docs/STATUS.md): measured numbers, missed targets, open problems
- [docs/UPGRADING.md](docs/UPGRADING.md): what changes for an existing configuration
- [docs/WHAT_I_GOT_WRONG.md](docs/WHAT_I_GOT_WRONG.md): predictions that turned out wrong
- [CONTRIBUTING.md](CONTRIBUTING.md): setup, gates, standards
- [SECURITY.md](SECURITY.md): reporting a vulnerability
