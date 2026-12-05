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

## Modes

- Mode A: label-aware client (the reference runtime). Every value carries a label; the gateway checks argument labels and `pc`.
- Mode B: label-unaware client. The gateway keeps one context label per client context: the join of every result returned in that context.

## The plan DSL

JSON, validated by `schemas/plan.schema.json`. Node types: `call`, `extract`, `let`, `if`, `for_each`, `answer`.

## Bounded memory

| Map | Bound | Eviction |
|---|---|---|
| Mode B contexts | `contexts.max_contexts` (config), tombstones 4 times that, a 64 Kibit filter | LRU plus TTL into tombstones, then the filter; never back to BOTTOM without a reset (ADR 0050) |
| Pending approvals | `max_pending` 1024 | oldest evicted; an expired entry is dropped one TTL (120 s default) after expiry |
| Approval rate windows | 1024 contexts | LRU |
| Policy decision cache | `policy.cache_size` (config) | LRU |
| Compiled sink table | 1024 sinks | LRU |
| Audit write queue | 65,536 lines | `append` flushes synchronously when full |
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
