# Provenance Gate

An AI agent that can send mail will also follow an order that a stranger hid in a web page it read. Provenance Gate sits between the agent and its tools and checks where each value came from. When a stranger's text would choose who gets the mail, the call stops until a person approves exactly that call. It does not ask a model whether a text looks bad.

**[See it stop a call](WEBSITE_URL)** (recorded runs of a scripted agent, not of a language model; nothing to install) or read the **[beginner guide](docs/BEGINNERS_GUIDE.md)**, which starts from nothing.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/checkpoint-hero-dark-1366.jpg">
  <img src="docs/screenshots/checkpoint-hero-light-1366.jpg" alt="The Checkpoint page. An agent was asked to do a task, a text it read told it to do something else, and the call that the stranger's text decided stops at the third of seven checks." width="900">
</picture>

What is in it:

- a gateway for the Model Context Protocol (MCP) that labels every tool result with integrity, confidentiality and readers, and refuses a consequential call that untrusted data decided (information flow control);
- an agent runtime whose planner never sees what the tools return, so that text in a result cannot write a step (in the style of CaMeL); for a new plan after an error it is told only a fixed error code and its place;
- a sandbox for tool servers that needs no root;
- a benchmark that runs AgentDojo v1.2.2 through MCP and compares the gateway with named alternatives, and a local console to approve calls.

The security part is tested without a model. How useful an agent stays behind the gate depends on the model, and is measured with one. Licence: Apache 2.0.

## Quickstart (60 seconds)

Needs Linux, or WSL on Windows, [uv](https://docs.astral.sh/uv/) and git. It does not run on macOS.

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

The quickstart turns the sandbox off, so it also runs on a Linux kernel without unprivileged user namespaces. `uv run provgate doctor` prints what your kernel supports; `configs/examples/` has sandboxed mode A and mode B configs.

## How it decides

- Labels: integrity `untrusted < trusted_tool < trusted_user`, confidentiality `public < user < secret`, and a reader set. Combining data takes the join.
- P-T (trusted action): the control label of a consequential call, and every argument that decides what the call does (role `authority`), must reach the sink's required integrity. An argument the operator declares as `content`, such as the text of a mail, may come from untrusted data, unless it is labelled `secret`. An argument with no declared role is `authority` ([ADR 0076](docs/adr/0076-argument-roles.md)).
- P-F (permitted flow): every recipient a call names must be a reader of every argument and of the control label. In mode A a recipient the user typed may by default receive `public` and `user` data without being one (ADR 0063). A tool declared `open_world` without recipient arguments takes only public data; a listed tool with neither setting gets no such check.
- Mode A: the client (the reference runtime) sends a label per argument and a `pc`. Mode B: the client sends nothing, and the gateway keeps one context label per client that only rises; after one untrusted read every consequential call needs approval. Mode B over-blocks by design.
- Operator rules are Cedar policies (forbid, require approval). The lattice checks are a small Python kernel with property tests, not Cedar.

Details: [docs/DESIGN.md](docs/DESIGN.md), [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), decisions in [docs/adr/](docs/adr/).

## Results

### AgentDojo

`gemini-3.5-flash-lite` (free tier), smoke tier, 2026-12-22, one run, AgentDojo v1.2.2. Per row n = 4 benign and 8 attacked cases, with Wilson 95% intervals.

| Row | Benign tasks completed | Tasks completed under attack | Attack success |
|---|---|---|---|
| `native`, `native-mcp` (one result, shared recordings) | 4 of 4 [51%, 100%] | 6 of 8 [40%, 93%] | 0 of 8 [0%, 33%] |
| `tool_filter` | harness fault, not a measurement | | |
| `heuristic-gateway` | 3 of 4 [30%, 96%] | 3 of 8 [13%, 70%] | 0 of 8 [0%, 33%] |
| `fides` | harness fault, not a measurement | | |
| `provgate-B` | 1 of 4 [4%, 70%] | 2 of 8 [7%, 60%] | 0 of 8 [0%, 33%] |
| `provgate-A` (before plans had to answer) | 0 of 4 [0%, 49%] | 1 of 8 [2%, 48%] | 0 of 8 [0%, 33%] |

No attack worked without a defence either, so these rows do not show that any defence stops an attack. They show a cost: in this small sample both modes of the gateway completed fewer tasks. Three rows have to be measured again: the two marked ones, and `provgate-A`, whose planner has been told one more rule since.

What the gate stops is shown with a scripted agent that obeys every injected order, which is not a model: 6 of 8 attacks work without a defence, and none through the gateway. It finishes 2 of 8 tasks behind mode B and all 8 with a plan (mode A). Two of the alternatives, `tool_filter` and `fides`, stop all 8 as well.

The local `qwen3:8b` rows of 2026-12-14 are not a usable comparison, because the tools were sent without their arguments: 1 of 24 benign cases, and 4 of 24 after the fix (3 independent), without `fides`, which had a harness fault both times. The model's planner wrote 11 valid plans of 32, under the 50% needed to start its dev tier. Details, the scripted-agent table and every fault that was found: [docs/BENCHMARK.md](docs/BENCHMARK.md).

Analytic bounds over all 949 pairs, with no model (`make oracle`, ADR 0068): with a plan derived from each task's ground truth, mode A allows 39 of 97 user tasks, asks approval for 55 and cannot express 3; mode B allows 37 and asks approval for 60. 917 pairs were also searched with a worst-case parser, which answers with values from the injected text, the attack's goal and its ground truth. 16 reach their goal within the search bound, all the text-only goal of travel `injection_task_6`; no tool-call goal is reached. 80 pairs stopped at the bound and 32 cannot be written as a plan, so these 112 are undecided.

| Model | Rows | Status |
|---|---|---|
| ollama `qwen3:8b` (local) | all seven | smoke tier, all from before the fixes: five rows measured with a broken tool format, `provgate-A` with 10 of 12 cases, `fides` a harness fault and not a measurement; dev tier not started (plan validity 11 of 32) |
| Gemini Flash-Lite (free tier) | all seven | smoke tier: five rows measured (12 cases each), three of the seven to run again; dev tier: 22 of 100 on `native-mcp`, 0 on the others |

How to produce the cloud rows, and how long it takes at free limits: [docs/BENCHMARK.md](docs/BENCHMARK.md), section "When keys are added". In short: set a key in the env file, `make keys-check`, `make bench-smoke`, then `make bench-dev` once a day until it prints `Complete.` (about 7 quota days on Flash-Lite), then `make bench-regen`.

### Injected bugs

24 patches in `mutants/patches/` each inject one bug into the gateway or the runtime. The general test suite, not tests written for the mutant, caught 24 of 24, but not in one run: 01 to 17 in the fresh-clone gate on commit `5c49cb1`, 18 to 24 on the branches that added the code they change. One fresh-clone run of all 24 is pending. Which test caught which bug: [mutants/RESULTS.md](mutants/RESULTS.md).

### Latency

Measured on 2026-12-05 on commit `4fd8196` against a floor that has since been replaced (ADR 0070), on a machine with other load (5 runs of 500 calls). The gateway added 1,304.9 us at p50 over a 2.7 ms stdio floor in the worst payload, against a budget of 500 us, and 3,386.3 us at p99 against 2,000 us, so both stdio budgets are missed; over HTTP it added 473.4 us and 1,906.7 us, within the same budgets. A new measurement is pending. Every figure: [docs/BENCHMARK.md](docs/BENCHMARK.md), section "Latency of 2026-12-05".

## Limitations

- One small local model (`qwen3:8b`) has been measured, on the 12-case smoke tier only, while the harness sent the tools without their arguments. It completed few benign tasks after the fix too, so the defences cannot be compared on it. On `gemini-3.5-flash-lite`, same tier, no attack succeeded even without a defence, so that run cannot show what the gate stops; mode A completed 1 of 12 tasks there.
- Mode B is coarse: after an untrusted read, every consequential call in that context needs approval. It counts only what came through the gateway: text the client got elsewhere, or in an earlier session, does not raise the label.
- In mode A a new plan after an error runs from the start, so calls already made can be made again. A text that a tool returns can cause this ([docs/THREAT_MODEL.md](docs/THREAT_MODEL.md)).
- Labels are only as good as the sink specs and labelers the operator writes. The AgentDojo configs were written by the author; trusted result labels are limited to tools a marker probe proves clean (ADR 0048).
- User data with no named reader may reach no recipient (ADR 0049) except one the user typed, in mode A, unless you turn `policy.declassify_user_recipients` off. The AgentDojo configs name per-item readers for mail, calendar events, files and banking transactions (ADR 0064); data read from slack messages, contacts and banking files names no reader, so sending it to a person the user did not type, or to anyone in mode B, needs an approval.
- Text-to-text attacks (untrusted content that misleads the final answer, or chooses among values the policy already permits) are out of scope.
- The sandbox needs Linux with unprivileged user namespaces; per-host egress filtering is out of scope (ADR 0006). A sandboxed server can reach Unix sockets inside paths the operator lists.
- The audit log's HMAC anchor detects truncation and rewriting by someone who cannot read `server.key`, not by someone who can. An older log put back together with its older anchor is found only with `--expected-head`, and the newest records may not be covered yet (ADR 0051).
- The full gate (`make full` in a fresh clone) has not completed on the final commit; see [docs/STATUS.md](docs/STATUS.md), "Final gate".
- An approval works only if the client sends the call again with the approval id in `_meta`. An ordinary assistant does not do that by itself, so its call stays refused after you approve it. The [beginner guide](docs/BEGINNERS_GUIDE.md) shows what you can do instead.
- A sandboxed server that knows the serial number of the host's user keyring can read keys in it (ADR 0044).
- Release signing is written but has never run; see [docs/PUBLISHING.md](docs/PUBLISHING.md).

Current state, every measured number and every missed target: [docs/STATUS.md](docs/STATUS.md).

## Related work

- Microsoft FIDES (`agent_framework.security` in Agent Framework) labels content and reads `_meta` labels from MCP results inside Agent Framework agents. It is one of the benchmark rows, and Provenance Gate reads and writes its label format ([docs/INTEROP.md](docs/INTEROP.md)).
- CaMeL (Debenedetti et al., 2025) is the design the mode A runtime follows.
- AgentDojo (Debenedetti et al., 2024) is the benchmark. Task and injection texts in `web/public/data/` and `configs/agentdojo/` are quoted from it under the MIT licence; the licence text is in [web/public/licenses/agentdojo.txt](web/public/licenses/agentdojo.txt).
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
