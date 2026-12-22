# Provenance Gate

An information-flow-control (IFC) gateway for the Model Context Protocol (MCP). It sits between an MCP client and a set of MCP servers (stdio and Streamable HTTP), labels every tool result with integrity and confidentiality, and refuses a consequential tool call whose arguments or control context were influenced by untrusted data, unless a person approves that exact call.

It ships with:

- a reference label-aware agent runtime in the CaMeL style: a planner that never reads tool results, a quarantined parser that returns only typed values, and an interpreter that carries a label on every value and a `pc` label through every branch and loop;
- a sandbox launcher for stdio servers that needs no root (Landlock, user, network, mount, PID and IPC namespaces, own session keyring, rlimits);
- a benchmark harness that runs AgentDojo v1.2.2 through MCP and compares the gateway with named alternatives.

**New to this?** The [beginner guide](docs/BEGINNERS_GUIDE.md) explains the idea from nothing, sets it up and shows how to change it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/gate-dark.png">
  <img src="docs/gate-light.png" alt="The checks a tool call passes, drawn as a stack of plates. An email address that came from a hotel review is stopped at the third plate, which asks whether that text may decide the call." width="720">
</picture>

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

24 patches in `mutants/patches/` each inject one bug into the gateway or the runtime. The general test suite, not tests written for the mutant, caught 24 of 24, but not in one run: 01 to 17 in the fresh-clone gate on commit `5c49cb1`, 18 to 24 on the branches that added the code they change. One fresh-clone run of all 24 is pending. Which test caught which bug: [mutants/RESULTS.md](mutants/RESULTS.md).

### Latency

Measured on 2026-12-05 on commit `4fd8196` against a floor that has since been replaced (ADR 0070), on a machine with other load (5 runs of 500 calls). The gateway added 1,304.9 us at p50 over a 2.7 ms stdio floor in the worst payload, against a budget of 500 us, so that budget is missed; over HTTP it added 473.4 us, within the same budget. A new measurement is pending. Every figure: [docs/BENCHMARK.md](docs/BENCHMARK.md), section "Latency of 2026-12-05".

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

- [docs/BEGINNERS_GUIDE.md](docs/BEGINNERS_GUIDE.md): the idea, setup, a blocked call, your own server, six worked changes, common errors
- [docs/DESIGN.md](docs/DESIGN.md): architecture, label model, modes, the plan language, rejected alternatives
- [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md): adversaries, threats, mitigations, residual risks
- [docs/BENCHMARK.md](docs/BENCHMARK.md): method, subsets, providers and limits, how to continue the run, threats to validity
- [docs/INTEROP.md](docs/INTEROP.md): label codecs and wire formats
- [docs/STATUS.md](docs/STATUS.md): measured numbers, missed targets, open problems
- [docs/UPGRADING.md](docs/UPGRADING.md): what changes for an existing configuration
- [docs/WHAT_I_GOT_WRONG.md](docs/WHAT_I_GOT_WRONG.md): predictions that turned out wrong
- [CONTRIBUTING.md](CONTRIBUTING.md): setup, gates, standards
- [SECURITY.md](SECURITY.md): reporting a vulnerability
