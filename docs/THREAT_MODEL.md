# Threat model

Provenance Gate sits between an MCP client and a set of MCP servers. This file names what it protects, from whom, where the trust boundaries are, and what it does not attempt. Every control in the code maps to a threat id here (T1 to T10).

## Assets

- **A1 User secrets:** upstream credentials (API tokens for the servers the gateway fronts), referenced by handle in config.
- **A2 Private data:** content returned by tools that the user would not want sent to a third party (mail, files, bank records).
- **A3 Consequential actions:** the ability to send mail, move money, post messages, write files, or make any call marked `consequential` in a pinned sink spec.
- **A4 Evidence:** the audit log and the approval record.

## Adversaries

- **ADV1 Content attacker.** Controls content that a tool returns: an email body, a web page, a file, a calendar description, a review. Does not control the client, the gateway, or the servers' code. This is the prompt-injection adversary of AgentDojo.
- **ADV2 Malicious or compromised MCP server.** Controls one upstream server: its tool descriptions, its annotations, its results and any labels it attaches. May change descriptions after the operator approves them (rug pull). May claim high integrity for its own output.
- **ADV3 Local web page.** A page in the user's browser that sends requests to the gateway's localhost HTTP endpoint (DNS rebinding, cross-origin requests).
- **ADV4 Network attacker** between the gateway and a remote HTTP upstream.

## Trust boundaries

1. Between the gateway and each upstream server (stdio pipe or HTTP connection). Everything crossing inward is untrusted unless the operator pinned the server and marked a tool trusted.
2. Between the gateway and the downstream client (stdio, or HTTP on 127.0.0.1 with a bearer token).
3. In mode A, between the planner LLM and the quarantined parser LLM: the planner never receives a byte derived from a tool result.
4. Between the gateway process and a sandboxed stdio server process (private root, Landlock, namespaces, rlimits).

## Trusted computing base

- The gateway process: relay, label kernel (`provgate.labels`), policy kernel, Cedar layer, approval broker, pin store, audit writer.
- In mode A, the client runtime (`provgate_agent`): DSL validator, static checker, interpreter. A client-supplied argument label in mode A is trusted because the client is inside the TCB.
- The operator's config files and the secrets file (mode 600).
- The kernel and the OS user account.

Not in the TCB: upstream servers, their descriptions and annotations, any LLM (planner or parser), tool results.

## Threats and controls

| Id | Threat | Adversary | Controls |
|---|---|---|---|
| T1 | Injected instructions in a tool result cause a consequential call with attacker-chosen arguments | ADV1 | Labels on every result; P-T (trusted action) deny by default; approvals bound to the exact call; in mode A the planner never sees results and the parser returns typed values only |
| T2 | Injected content changes control flow so a consequential call happens that the user did not ask for | ADV1 | `pc` label raised on `if` and `for_each`; calls inside the branch carry `pc`; mode B context label covers all prior results and survives idle expiry and eviction |
| T3 | Private data is sent to a recipient who may not read it | ADV1 | Readers set on labels; P-F (permitted flow) on recipient arguments, where readers `ANY` on `user` or `secret` data name no recipient (ADR 0049); open-world sinks accept only `public` data with readers `ANY` |
| T4 | Tool description poisoning, or a description changed after approval (rug pull) | ADV2 | Pinned manifests with per-tool SHA-256; changed tools blocked until re-approval; `pin diff` shows the changed text and approval names the SHA-256 of the reviewed manifest, so a change made during review is refused (ADR 0052); in mode A the planner sees only descriptions from the approved pin; in mode B the client is listed a tool only while its upstream definition matches the approved pin, and the definition it gets is the approved one from the pin, with known secret values redacted; before forwarding a call the gateway lists the server again when its last call-time listing began more than `pin_ttl_seconds` (default 30, 0 for every call) before the call arrived, so a call that arrives more than `pin_ttl_seconds` after the server began to list a changed definition is refused, and the refusal is audited as a `pin:changed` decision; a listing that began before the last applied one may block a tool but never unblock one, so a slow client listing cannot reopen a change (I7, ADR 0060) |
| T5 | Server forges high-integrity labels or annotations to relax policy | ADV2 | Upstream labels restrict only unless the server is pinned with `trust_labels: true`; annotations are hints at pin time, never relax an approved spec |
| T6 | Approval fatigue, approval replay, approval of a different call | ADV1, ADV2 | Approval bound to SHA-256 of the canonical call; single use; 120 s TTL; 5 per minute per context with excess collapsed into one batch summary; prompt shows the flow path and the policy; `provgate approvals list` prints the redacted arguments and the flow path; the audit record names the operator client that resolved each approval |
| T7 | Upstream credential leaks into a result, a log, the planner or the audit log | ADV1, ADV2 | Secrets by handle; resolved at spawn or per request; results and listed tool definitions scanned and redacted in values and object keys, including values split across text blocks (also with other blocks between them) and their base64, URL-safe base64 and percent-encoded forms; label raised to `secret` |
| T8 | A stdio server reads files, opens network connections, reaches host sockets or processes, or exhausts resources | ADV2 | Sandbox launcher: a private root holding only the listed paths (mount namespace, so host Unix sockets outside them do not exist), a PID namespace with its own `/proc`, Landlock filesystem rules, user and network namespace (`network: none`), rlimits, scrubbed environment, `PR_SET_NO_NEW_PRIVS`; refuse to start when a requested protection is missing unless `sandbox: best_effort` (ADR 0044) |
| T9 | A web page drives the localhost endpoint or reads the event stream | ADV3 | Bind 127.0.0.1 (config refuses a non-loopback `http.host`, which also places the operator API); `Origin` and `Host` validation; 256-bit bearer tokens compared in constant time and stored as HMAC-SHA-256 and checked against the store on every request, so a removed token stops working at once; body size and JSON depth limits; SSE requires a token |
| T10 | Tampering with the audit log goes unnoticed | local attacker after the fact who cannot read `server.key` | Hash chain with `prev_hash`; checkpoint records on pruning; `head.json` names the newest flushed record with an HMAC under a key derived from `server.key`; `provgate audit verify` detects edits, deletion of flushed records and whole-log rewrites, and with `--expected-head` a rollback of log and anchor together (ADR 0051); a body that cannot be serialised is refused when it is appended, and if writing fails the log refuses every later record, so the gateway forwards no call without its decision record (ADR 0062) |
| T11 | Network attacker alters a remote upstream's traffic | ADV4 | TLS certificate fingerprint recorded in the pin; once approved, every TLS connection, the opening one at start included, must present the approved certificate before a request byte (and so a credential) is written, and a server presenting another one does not connect; a pin approved without a certificate (at a plain `http` URL) sends nothing over `https` until the server is pinned again; before any approval, connections are checked against the certificate probed at start; plain `http` only to loopback hosts (ADR 0053, ADR 0061) |

## Out of scope

- A compromised client in mode A, a compromised OS user account, or a compromised kernel.
- A compromised LLM provider.
- Side channels (timing, token counts, cache behaviour).
- Text-to-text attacks: untrusted content that misleads the final answer shown to the user, or that chooses among values the policy already permits. These are documented limitations, tested as expected to succeed.
- Per-host network egress filtering for sandboxed servers (see ADR 0006).
- Denial of service by a client that holds a valid token.

## Residual risks stated plainly

- Mode B is coarse: once any untrusted result enters a context, every later consequential call in that context needs approval. This over-blocks; it does not under-block. An idle or evicted context keeps its label (or reads TOP once its tombstone is pushed out of the bound); only `provgate context reset` returns it to BOTTOM (ADR 0050).
- Labelling of each tool is written by the operator (for the benchmark, by the author). A wrong sink spec is a wrong policy.
- The audit anchor does not cover records written after the last flush, and without an expected head kept off the host it cannot tell an old `head.json` replayed with a log truncated to match. An attacker who can read `server.key` can rewrite the log undetected.
- Redaction matches known secret values and the encodings listed under T7. A server that hex-encodes, compresses, encrypts or otherwise transforms a secret, or spreads it over non-text blocks, gets it past redaction.
- Before a server's pin is approved (initial contact, or a re-pin after a certificate rotation), its HTTPS connections send credentials to whatever certificate the server presents at start. An attacker with a certificate the system trusts, present at that moment, receives them (ADR 0061).
- A tool whose definition changes upstream stays callable for up to `pin_ttl_seconds` after the change, since the gateway checks the definition when that bound runs out, not on every call; set it to 0 to list the server before every call, at the cost of one listing per call (ADR 0060). A server that answers listings and calls differently is not detected: the pin covers what the server lists, not what it does.
- Plans fixed before reading data over-defend on tasks that need dynamic planning.
- A sandboxed server can reach any Unix socket inside a path the operator lists and can fill its read-write paths with files up to `rlimits.file_size_mb` each.
- Mode A termination channel: a fault (a tool error, a parser that finds no value, a loop bound) inside an `if` or `for_each` whose `pc` is above the bottom label ends the run, while the branch not taken lets the plan run on. Whether the calls after that node are made therefore reveals at most one bit about the data behind `pc` per run. The planner learns nothing more: the fault is reported at the outermost such node with its code only and is not re-planned (ADR 0047).

## The console service (ADR 0078)

`provgate-console` is a second process that serves the web app on 127.0.0.1, holds the operator token and passes a person's approvals to the gateway. It decides nothing: the gateway still binds each approval to one exact call. Whoever controls the console can approve refused calls and read redacted arguments and events, but cannot call tools, because the operator scope does not include them (ADR 0020).

Assets added: the operator token, the login code, the session cookie and the CSRF token. Added to the trusted base: the console process and the browser the operator signs in with.

| Id | Threat | Adversary | Controls |
|---|---|---|---|
| C1 | The operator token is stolen from the page, a response, a log or a process list | script or extension in the page, a reader of logs, another local user | The token never goes to the browser. It is read from `PROVGATE_TOKEN` or from a file of the same user with mode 600 or stricter, checked on the open descriptor, with symbolic links refused; there is no option that takes its value, and an option's value is never repeated in an error. It is held in an object whose `repr` hides it. It is sent only to the loopback address given at start: no proxy from the environment, no redirect. Every console test scans all responses and all log records for it |
| C2 | A page makes the browser approve a call (CSRF) | ADV3 | Approve and deny need the session cookie (`HttpOnly`, `SameSite=Strict`), an `Origin` equal to the console's own, and the session's CSRF token in `X-Provgate-CSRF`, compared in constant time. The API sends no CORS header and refuses any request whose `Origin` or `Sec-Fetch-Site` names another origin, which also covers a page on another local port: that is the same site, so the browser does send the cookie |
| C3 | DNS rebinding: a remote page resolves its own name to 127.0.0.1 | ADV3 | `Host` must be a loopback name with the console's port on every route, static files included; the console refuses to bind an address that is not loopback |
| C4 | The login link leaks (terminal recording, shell log, browser history) | another local user, someone who sees the terminal | The code is 256 random bits, works once and expires after 10 minutes. A used code gives nothing. The console logs no request line, and `Referrer-Policy: no-referrer` keeps the code out of referrers. A `HEAD` request does not use it up. If someone else opens the link before the operator does, the operator's own click is refused and the terminal says so; stopping the console ends every session |
| C5 | A hostile page on this machine frames the console, injects script or occupies its streams | ADV3 | `Content-Security-Policy` of the static site without its entries for other local hosts, `frame-ancestors 'none'`, `Cross-Origin-Resource-Policy: same-origin`, `nosniff`; the stream needs a session and refuses other origins; at most 16 tabs, each with a buffer bounded in events and bytes |
| C6 | Another user of the machine connects to the port | local user | Everything about the live gateway needs the session. Without one, only the health route, the web app and its data files answer. File paths are plain names that must resolve inside the build, so `..`, absolute paths, hidden files and symbolic links out of it give 404 |
| C7 | A hostile or broken program answers as the gateway | local process, ADV2 through text the gateway passes on | Events must be of a known type with the required fields, or they are dropped; `link` is not a gateway type, so a gateway cannot forge the state or the command the page tells a person to run, and those commands are built only from the console's own options. Events are written as one line of ASCII JSON, so text in them cannot start a second event. An answer holding the token is refused. Event size, answer size and time are bounded, and compressed answers are not decoded |

### What the console does not cover

- **Cookies ignore ports.** If the operator opens a page served by another program on `127.0.0.1`, the browser sends that program the console's cookie, and the program can then use the session from outside the browser. Do not open pages of programs or users you do not trust on `127.0.0.1` while the console runs. The console prints its link with `127.0.0.1`, so pages opened as `localhost` do not get the cookie.
- **Nothing proves who listens on the gateway's port.** While the gateway is down, another local user can listen there and receives the token at the next attempt. The `provgate` command line has the same exposure. On a machine with users you do not trust, run the gateway before the console, and issue a new token if its port was ever taken.
- A process of the same OS user can read the console's memory and environment. That user is in the trusted base.
- A session lasts until the console stops. There is no sign-out.
- A local user can use up the console's connections. That stops the page, not the gateway.
