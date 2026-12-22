# Design

Security is a property of the interpreter and the gateway, tested without an LLM; utility is a property of the model, measured with one.

## Architecture

```
MCP client --(stdio | Streamable HTTP)--> provgate gateway --(stdio via sandbox | HTTP)--> MCP servers
                                           |
                                           +-- interceptor chain (mcp_relay)
                                           |     decode -> label -> codec -> policy -> approval -> audit -> encode
                                           +-- label kernel (provgate.labels): pure lattice, no I/O
                                           +-- Cedar operator policy behind a decision cache
                                           +-- pins, approvals, audit log, secrets, SSE events
```

Packages and dependency direction: `mcp_relay` <- `provgate` <- `provgate_agent` <- `provgate_bench`. The web app reads JSON produced by `provgate_bench` and the gateway's SSE stream; schemas are in `schemas/`.

## Label model

See section "Labels" below and `packages/provgate/src/provgate/labels.py`. (Filled in as the kernel lands.)

### Recipients the user named (ADR 0063)

P-F compares the readers of every input (each argument and the control label) with the recipients of the call. In mode A one exception applies. A recipient is endorsed when it is read from an argument whose own label, joined with `pc`, has integrity `trusted_user`: it came from the user's request, because the planner never sees tool data, and it was not chosen under a branch or loop on lower-integrity data. An endorsed recipient counts as a reader of the call's `public` and `user` inputs, for that call only; `secret` inputs and labels themselves are unchanged. A recipient assembled from user text and tool text is below `trusted_user` and is not endorsed; the host of a URL or the domain of an address the user typed is, unless another recipient argument of the same call that does not qualify yields the same recipient. Open-world sinks with no recipient are unchanged, and mode B never endorses, because the gateway cannot tell where a mode B argument came from.

At the gateway, the argument's own label is its effective label in the fides-gateway label map the client sent: the nearest entry on or above the argument joined with every entry inside it, so the request root (the join of all arguments) counts only for an argument without an entry of its own or above it. P-F also reads each argument's own label, and P-T the same label with its integrity bounded by the root, so the gateway judges each argument as the runtime does (ADR 0063, Amended). The runtime's pre-check and static flow check call the same kernel function (`endorsed_recipients`) on the labels it sends, and a property test checks that both sides endorse the same recipients and decide alike. Every forwarded call that relied on an endorsed recipient writes a `declassify` audit record naming the decision id, the redacted recipient and the inputs it was made a reader of.

The threat this accepts is that the user asked for it: data the plan sends to an address the user typed is not checked against readers, so a mistyped address or a plan that sends more than the user meant is not caught. Injected text gains nothing from it: in mode A it cannot change the plan, choose an endorsed recipient or decide whether the call is made, and on a consequential sink it still fails P-T. This is the rule of CaMeL's example mail policy (a recipient that comes from the user, or one that may read all the data), applied to every sink with recipient arguments, with `pc` always counted and `secret` data excluded.

Switch: `policy.declassify_user_recipients` (gateway config) and `RuntimeConfig.declassify_user_recipients` (runtime), default `true`; set both to `false` for the ablation.

## Modes

- Mode A: label-aware client (the reference runtime). Every value carries a label; the gateway checks argument labels and `pc`.
- Mode B: label-unaware client. The gateway keeps one context label per client context: the join of every result returned in that context.

## The plan DSL

JSON, validated by `schemas/plan.schema.json`. Node types: `call`, `extract`, `let`, `if`, `for_each`, `answer`.

## The console

`provgate-console` (`packages/provgate-console`, ADR 0078) is a separate process between the browser and the gateway. It serves the built web app and a small API, and holds the operator token so that the page never does.

```
browser tabs --(session cookie, CSRF token)--> provgate-console --(operator token, HTTP and SSE)--> provgate gateway
     ^                                              |
     +-- /api/events: one bounded buffer per tab <--+-- one stream for all tabs
```

| Module | Does |
|---|---|
| `cli`, `server` | options, one-sentence errors, the socket, prompt shutdown |
| `token`, `login` | the operator token; the one-time code, session cookie and CSRF token |
| `guard`, `app`, `site` | `Host` and origin checks and security headers; routes; files of the web build |
| `gateway`, `contract`, `sse` | requests to the gateway; what is accepted from it; event framing |
| `follower`, `hub`, `link` | the one event stream with reconnection; the fan-out to tabs; the link's state and the command that fixes it |

It imports nothing from the other packages (import-linter). `schemas/console.schema.json` and `schemas/events.schema.json` are the contract: the console's tests check what it sends and accepts against them, and `packages/provgate/tests/test_console_contract.py` checks the gateway's real answers.

**Events.** `GET /api/events` starts with a `link` event, then the gateway's `hello` when connected, then the gateway's events with the same content. A `link` event follows each change of the connection and each scheduled attempt. A tab that reads too slowly loses its oldest events; it sees this as a gap in `seq`.

**Link states.** `connecting`, `connected`, `unreachable` (tries again after 0.5 s, doubling to 30 s, each delay cut by up to half at random), and three that need a person, after which the console stops trying: `token_missing`, `token_rejected` and `version_mismatch`. The state carries the exact command in `fix` where one command helps. In every state other than `connected` the web app and its data files still work.

**Approvals.** A decision is sent to the gateway once and never repeated. If the answer is lost the page gets `gateway_unavailable`, and the list of pending approvals shows what happened.

| Bound | Value |
|---|---|
| Tabs | 16; the next gets 503 `too_many_tabs` |
| Buffer per tab | 256 events and 8 MiB, oldest dropped and counted |
| One gateway event | 4 MiB, then the connection is dropped |
| One gateway answer | 16 MiB and 10 s |
| Silence on the stream | 45 s, three missed heartbeats, then reconnect |
| Sessions | 1 per start of the console |
| Wait for a stalled tab at shutdown | 2 s |

## Bounded memory

| Map | Bound | Eviction |
|---|---|---|
| Mode B contexts | `contexts.max_contexts` (config), tombstones 4 times that, a 64 Kibit filter | LRU plus TTL into tombstones, then the filter; never back to BOTTOM without a reset (ADR 0050) |
| Pending approvals | `max_pending` 1024 | oldest evicted; an expired entry is dropped one TTL (120 s default) after expiry |
| Approval rate windows | 1024 contexts | LRU |
| Policy decision cache | `policy.cache_size` (config) | LRU |
| Compiled sink table | 1024 sinks | LRU |
| Audit write queue | 65,536 records, numbered and not yet hashed (ADR 0062) | `append` flushes synchronously when full |
| Event bus subscriber queues | 256 events, 16 subscribers | oldest event dropped and counted; a 17th subscriber gets 503 |
| Label tables for in-flight results | one per request | dropped when the response is sent |
| Bench record cache | on disk, explicit | never pruned silently |

## Rejected alternatives

| Alternative | Reason | ADR |
|---|---|---|
| Restricted Python as the plan language | Larger to verify; CaMeL's authors note the interpreter's complexity as a weakness | 0003 |
| Rego (as in fides-gateway) | Compatibility is handled at the label wire format; Cedar is analysable and has a Python binding with wheels | 0004 |
| Kernel checks in Cedar | Hot-path latency and a smaller trusted core | 0004 |
| A Rust gateway | Python lets the gateway share the MCP SDK and the bench; the hot path is a dictionary lookup after warm-up | 0010 |
| A live hosted playground | Would need hosted LLM keys and a sandbox for untrusted servers; the static replay shows the same traces | 0010 |
| Per-host egress filtering in the sandbox | Landlock network rules are port based and need ABI 4; namespace filtering needs root | 0006 |
| Signed manifests | No upstream signer exists to verify against; pins are hashes the operator approves | 0005 |
