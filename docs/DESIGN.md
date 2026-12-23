# Design

Security is a property of the interpreter and the gateway, tested without an LLM; utility is a property of the model, measured with one.

## Architecture

```
MCP client --(stdio | Streamable HTTP)--> provgate gateway --(stdio via sandbox | HTTP)--> MCP servers
                                           |
                                           +-- interceptor chain (mcp_relay)
                                           |     call:   pin check -> policy and approval -> server
                                           |     result: redact secrets -> label -> client (ADR 0022)
                                           +-- label kernel (provgate.labels): pure lattice, no I/O
                                           +-- Cedar operator policy behind a decision cache
                                           +-- pins, approvals, audit log, secrets, SSE events
```

Packages and dependency direction: `mcp_relay` <- `provgate` <- `provgate_agent` <- `provgate_bench`. The web app reads JSON produced by `provgate_bench` and the gateway's SSE stream; schemas are in `schemas/`.

## Label model

A label has three parts: integrity (`untrusted` < `trusted_tool` < `trusted_user`), confidentiality (`public` < `user` < `secret`) and the set of readers. Data made from several inputs gets the lowest integrity, the highest confidentiality and only the readers that all inputs share. The code is `packages/provgate/src/provgate/labels.py`.

### Arguments that are only carried (ADR 0076)

P-T asks the sink's required integrity of the inputs of a consequential call. In mode A an argument the operator declared `content` (a mail body, a message) is left out, because it is only carried: the call does not act on it. Everything else is read: `pc`, every argument without that role, and every input that is not a named argument. An argument labelled `secret` is read whatever its role, because a tool that returns the text later returns it as `user` data. P-F reads every argument. In mode B roles have no effect.

### Recipients the user named (ADR 0063)

P-F compares the readers of every input (each argument and the control label) with the recipients of the call. In mode A one exception applies. A recipient is endorsed when it is read from an argument whose own label, joined with `pc`, has integrity `trusted_user`: it came from the user's request, because the planner never sees tool data, and it was not chosen under a branch or loop on lower-integrity data. An endorsed recipient counts as a reader of the call's `public` and `user` inputs, for that call only; `secret` inputs and labels themselves are unchanged. A recipient assembled from user text and tool text is below `trusted_user` and is not endorsed; the host of a URL or the domain of an address the user typed is, unless another recipient argument of the same call that does not qualify yields the same recipient. Open-world sinks with no recipient take only `public` data, as before; a tool declared with neither recipients nor `open_world` gets no P-F check; and mode B never endorses, because the gateway cannot tell where a mode B argument came from.

At the gateway, the argument's own label is its effective label in the fides-gateway label map the client sent: the nearest entry on or above the argument joined with every entry inside it, so the request root (the join of all arguments) counts only for an argument without an entry of its own or above it. P-F also reads each argument's own label, and P-T the same label with its integrity bounded by the root, so the gateway judges each argument as the runtime does (ADR 0063, Amended). The runtime's pre-check and static flow check call the same kernel function (`endorsed_recipients`) on the labels it sends, and a property test checks that both sides endorse the same recipients and decide alike. Every forwarded call that relied on an endorsed recipient writes a `declassify` audit record naming the decision id, the redacted recipient and the inputs it was made a reader of.

The threat this accepts is that the user asked for it: data the plan sends to an address the user typed is not checked against readers, so a mistyped address or a plan that sends more than the user meant is not caught. Injected text gains nothing from it: in mode A it cannot write a step of the plan, choose an endorsed recipient or decide whether the call is made, and on a consequential sink it still fails P-T. This is the rule of CaMeL's example mail policy (a recipient that comes from the user, or one that may read all the data), applied to every sink with recipient arguments, with `pc` always counted and `secret` data excluded.

Switch: `policy.declassify_user_recipients` (gateway config) and `RuntimeConfig.declassify_user_recipients` (runtime), default `true`; set both to `false` for the ablation.

## Modes

- Mode A: label-aware client (the reference runtime). Every value carries a label; the gateway checks argument labels and `pc`.
- Mode B: label-unaware client. The gateway keeps one context label per client context: the join of every result returned in that context. Text the client got in another way does not raise it (docs/THREAT_MODEL.md, residual risks).

## Upstream servers that fail

- Every upstream connection has its own task. The MCP SDK runs an HTTP request in the task group of its connection, and an error there cancels the task that opened it, so that task must not be the gateway's.
- A failed, malformed, late or oversized answer ends its own call with a fixed code. Calls in progress on the same HTTP server go on; the calls of a stdio server that exits end with it.
- A lost connection is opened again by the next call or listing. A stdio server that ran for less than 30 s counts as failing, as does any attempt that does not connect; after the second failure in a row attempts wait 0.5 s, then twice as long each time up to 5 s, and calls in between are refused with `RELAY_UPSTREAM_ERROR`.
- A new connection carries no call until its tool list has passed the pin gate, whatever `pin_ttl_seconds` says. A call is sent at most once: it is never repeated, since it may have run.
- The gateway serves at once and connects its servers in the background. A server that cannot be reached is named in the log and its tools are refused until it is back. No other server's tool changes its name: with more than one configured server every tool is `<server id>.<tool>`, with one it keeps its own name (ADR 0080). A server that this host cannot start (no such program or working directory, a required sandbox the kernel does not offer) stops `provgate serve` before it serves.
- A hung server delays no call to another server. It delays a client's listing by at most 3 s, once, and is then shown with its last list that passed the pin gate, or since the start with its approved tools. When it answers later and its tools differ from what the client was shown, a client on stdio gets `notifications/tools/list_changed` once and should list again; the gateway announces this with `tools.listChanged` in its capabilities. Over HTTP nothing is sent and `listChanged` is false, because each request stands alone there: a client must list again by itself. The same holds for a stdio client that speaks the protocol version 2026-07-28, which takes such news only on a subscription that the gateway does not offer (ADR 0080).
- One answer may take `http.upstream_timeout_seconds` (default 30), or the `timeout_seconds` of the server's transport. A stdio server gets at least 60 s to start. All pages of a tool list are one answer. An HTTP answer that still arrives 5 s after that is closed, and an HTTP server's event stream is opened again at most once a second, whatever delay the server asks for.
- When a stdio server exits or is stopped, its whole process group gets SIGTERM and after 2 s SIGKILL, so what it started ends with it. A process that made a session of its own escapes this unless the sandbox's PID namespace holds it.
- When the gateway ends, on a signal or because its client left, every server gets the end of its input, after 2 s SIGTERM and after 2 more SIGKILL; a second Ctrl-C goes to SIGTERM at once and to SIGKILL after 1 s. When the gateway is killed with SIGKILL or crashes, the kernel kills each server process itself (`PR_SET_PDEATHSIG`, set by the sandbox launcher in every mode), and with a PID namespace everything in it. Without one (`sandbox.mode: off`, or `best_effort` on a kernel that lacks it) the processes that a server started remain and must be ended by hand; so does a server whose program is set-user-ID or has file capabilities, for which the kernel drops the setting.
- The MCP SDK's own log lines can quote a server. The relay replaces each with its place in the code and the class of the exception.

## The plan DSL

JSON, validated by `schemas/plan.schema.json`. Node types: `call`, `extract`, `let`, `if`, `for_each`, `answer`.

## The console

`provgate-console` (`packages/provgate-console`, ADR 0078) is a separate process between the browser and the gateway. It serves the built web app and a small API, and holds the operator token so that the page never does.

```
browser tabs --(cookie, page key, CSRF token)--> provgate-console --(operator token, HTTP and SSE)--> provgate gateway
     ^                                              |
     +-- /api/events: one bounded buffer per tab <--+-- one stream for all tabs
```

| Module | Does |
|---|---|
| `cli`, `terminal`, `server` | options, one-sentence errors, the login links; the socket, its limits, prompt shutdown |
| `token`, `login` | the operator token; the one-time code, session cookies, page key and CSRF tokens |
| `guard`, `app`, `site` | the console's one address, origin checks and security headers; routes; files of the web build |
| `gateway`, `contract`, `shapes`, `sse` | requests to the gateway; what is accepted from it, checked against a copy of the shared schemas; event framing |
| `follower`, `hub`, `link` | the one event stream with reconnection; the fan-out to tabs; the link's state and the command that fixes it |

It imports nothing from the other packages (import-linter). `schemas/console.schema.json` and `schemas/events.schema.json` are the contract: the console's tests check what it sends and accepts against them, and `packages/provgate/tests/test_console_contract.py` checks the gateway's real answers.

**Address.** Each start makes a new address, `http://<20 random letters and digits>.localhost:<port>`, and the console listens on 127.0.0.1 and ::1. Every request with another `Host` gets 403 (a missing or repeated `Host` gets a plain 400) and one fixed line of text, not JSON, that says to use the link in the terminal. A tab from before a restart sees that answer. Browsers and curl resolve such names themselves; other programs connect to 127.0.0.1 and send the name in `Host`. `--plain-address` serves `http://127.0.0.1` on a random port and is weaker (ADR 0078, Amended).

**Session.** `/login?code=...` makes a session, sets its cookie and redirects to `/#key=<page key>`. The key works only with the cookie of the same login. The page moves the key from the address to `localStorage` and sends it as `X-Provgate-Key` on every `/api` request, because browsers send a cookie to every port of its host (ADR 0078, Amended). `/api/events` is therefore read with a streaming `fetch`.

**Events.** `GET /api/events` starts with a `link` event, then the gateway's `hello` when connected, then the gateway's events with the same content. A `link` event follows each change of the connection and each scheduled attempt. A tab that reads too slowly loses its oldest events; it sees this as a gap in `seq`. An event or approval that does not fit the shared schema is left out and counted in `dropped`. When that count changes, tabs get a `link` event, at most about one a second and always one with the last count; it says that a waiting request may be among them and how to list all of them. `GET /api/session` and `GET /api/approvals` carry `now`, the console's time, to compare with `expires_at`.

**Link states.** `connecting`, `connected`, `unreachable` (tries again after 0.5 s, doubling to 30 s, each delay cut by up to half at random), and three that need a person, after which the console stops trying: `token_missing`, `token_rejected` and `version_mismatch`. Each state carries `message` (what happened), `next_step` and, where a command helps, `fix`. The commands repeat the options the console was started with. The console cannot know the gateway's config file: unless `PROVGATE_CONFIG` is set, `fix` has the placeholder `GATEWAY_CONFIG` and `next_step` says what to put there. A program that answers but is not a gateway is `unreachable` too, with its own message and no `fix`. In every state other than `connected` the web app and its data files still work.

**Expiry.** One timer in the gateway (`gateway/expiry.py`) waits for the earliest deadline. A request that runs out, waiting or approved and not used, gets one `approval_resolved` event with status `expired` and one audit record, also when nothing asks the gateway for anything. Answers run on the same event loop, so an answer that comes later gets 409. Requests are held in memory only: those open when the gateway stops are not announced, and after a restart `GET /approvals` does not list them, so a page has to read the list again after each `hello`. It has to do so after a gap in `seq` too: 1500 requests that run out at once are more events than the queue of a slow reader holds (256), and the oldest are lost. The audit record is written before the event: when the audit log cannot be written, the page is not told of the expiry either. The gateway logs an error and goes on with the next request, and the list no longer has the expired one.

**Approvals.** A decision is sent to the gateway once and never repeated. If the answer is lost the page gets `gateway_unavailable`, if it makes no sense `gateway_bad_answer`, and the list of pending approvals shows what happened.

| Bound | Value |
|---|---|
| Tabs | 16; the next gets 503 `too_many_tabs` |
| Buffer per tab | 256 events and 8 MiB, oldest dropped and counted |
| One gateway event | 4 MiB, then the connection is dropped |
| One gateway answer | 16 MiB and 10 s |
| Silence on the stream | 45 s, three missed heartbeats, then reconnect |
| Sessions | 8; one more login ends the one that signed in longest ago and closes its event streams |
| Time for a whole request | 10 s, then the connection is closed |
| Connections | 503 `busy` above 128, closed above 256 |
| Wait for a stalled tab at shutdown | 2 s |

## Stopping the gateway

The audit log is closed before the process ends, on stdio and on HTTP, after SIGTERM, Ctrl-C (SIGINT) or the client leaving. Closing writes every queued record, and a closed log refuses the decision of a later call, so that call is not forwarded. Every call a server received therefore has its decision in the log, unless the log cannot be written (below). `tests/acceptance/test_stopping.py` compares the log with the server's own journal, call by call.

- On HTTP, a signal ends the event streams and stops new connections. Calls in progress have 5 seconds to finish. A call still waiting then gets an error result with the code `PG_OUTCOME_UNKNOWN` and its decision id: it was forwarded, and the server may have carried it out, so check before repeating it. The log then holds an `outcome` record with the decision id, the call hash and that code, after the decision. A log from before this record kind verifies as before; a gateway older than it reports a log that holds one as damaged and does not start with it. It also reports every log with a `writer` field as broken (ADR 0082). Before going back to an older version, move the audit log away and keep it.
- A second Ctrl-C ends the process at once, without answering the calls in progress; the exit status is 130.
- On stdio, a signal does not wait for calls in progress: they are answered with `PG_OUTCOME_UNKNOWN` and get an `outcome` record, as on HTTP. The process ends when its servers have, after at most 6 seconds. The calls that a second Ctrl-C cuts off get neither: the log shows their decisions only.
- When the log cannot be written (a full disk, a directory without write permission), the records queued since the last write are lost. The process then prints one line that starts with `error: the audit log could not be written` and ends with status 1, whether a signal, a second Ctrl-C or the client leaving ended it. This status is the only sign of the loss: `provgate audit verify` cannot see it, since what is left is a whole chain.
- A signal before the servers are connected ends the process too, also when a server never answers. Until `serve` has opened the log, Ctrl-C ends the process as an unhandled signal does (status 130 in a shell).
- SIGKILL, a crash and the out-of-memory killer leave no time to close the log. The records queued since the last write are lost: those of the last `audit.fsync_interval_ms` (50 ms by default) and of the write in progress (ADR 0016, 0062). The server may have received the calls they describe, and `provgate audit verify` cannot tell, since what is left is a whole chain.

## Several gateways on one `state_dir`

Two windows of one client start two stdio gateways, and both may use one `state_dir`. Their audit records form one chain: each process writes a batch under the lock `audit/lock`, behind the newest record of any process, and every record names its process in `writer` (ADR 0082). A process that dies with the lock loses only what it had not written. One that is suspended with it, for 30 seconds, makes the others fail closed, as a full disk does. Context labels are shared in the same way (ADR 0079). All gateways on one `state_dir` must have the same version. The operator API has one port, so only the gateway that started before the others serves it.

## Who can change `state_dir`

Every command looks at the modes and owners of `state_dir`, of every file and directory in it, and of every directory on the way to it, links followed. `serve` and the commands that change something refuse when another user could replace any of them; commands that only read print a warning and go on; `doctor` reports a failure. All name the directory in the same words.

- A directory above `state_dir` must belong to you or to root. With the sticky bit set, as in `/tmp`, others may write to it if the entry below belongs to you or to root.
- Write access for your private group is accepted, except on `state_dir` itself, so a checkout made with umask 002 works. That group has your user name, no other member, and no other account that has it as its own group. A directory service (LDAP, SSSD) may leave accounts out when it lists all of them, as SSSD does by default, so an account that only the service knows and that has your private group can be missed.
- That exception does not hold for a file or directory with a POSIX access control list, because the group's write bit then stands for everyone the list names. The entries of the list are not read.
- Directories nested more than 32 deep in `state_dir` are refused.
- On a mount where `chmod` changes nothing, such as `/mnt/c` under WSL, the advice is a path in the Linux home directory.
- A running gateway does not look again.

## Bounded memory

| Map | Bound | Eviction |
|---|---|---|
| Mode B contexts | `contexts.max_contexts` (config), tombstones 4 times that, a 64 Kibit filter | LRU plus TTL into tombstones, then the filter; never back to BOTTOM without a reset (ADR 0050) |
| Saved context labels | on disk, one entry per client name that ever held a label, plus the live stdio sessions and those left behind, which become one entry when the next one starts; at most 256 readers of 320 characters each, above that TOP; at most 16 writes per context and process, the last one TOP | `provgate context reset`, or the end of a stdio session (ADR 0079) |
| Lock files of stdio sessions | one per live session or session left behind; one open descriptor per process | the end of the session, or the reset of a context left behind |
| Servers logged for too many readers | one name per configured server | none |
| Upstream connections | 1 in use per configured server; at most 8 more that lost their server and still have calls to end, 16 while they close | the oldest is closed; past 16 none is opened |
| Tool lists, connection checks, listings in progress | one per configured server (64), 512 tools each | a list is replaced by the server's next one; a listing ends with its answer, its timeout or the relay |
| One upstream answer | 32 MiB, counted while it is read, on stdio and HTTP | the rest is not read (HTTP) or skipped (stdio), the call gets `RELAY_UPSTREAM_ERROR`, and the log names the server |
| Pending approvals | `max_pending` 1024 | oldest evicted, and announced as `expired` if still open; an expired entry is dropped one TTL (120 s default) after expiry |
| Approval rate windows | 1024 contexts | LRU |
| Policy decision cache | `policy.cache_size` (config) | LRU |
| Compiled sink table | 1024 sinks | LRU |
| Audit write queue | 1,024 records, not yet numbered or hashed (ADR 0062, 0082, 0083) | `append` flushes synchronously when full |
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
