# 0045: The approval call hash covers the control label and the forwarded _meta

- Status: accepted
- Date: 2026-12-05

## Context

An approval is consumed for one exact call, identified by a SHA-256 call hash. The hash covered the server id, tool, arguments, argument labels and context id. Two parts of what the gateway acts on were missing:

- The control label. In mode A it is the runtime's `pc`. The same arguments sent under a different branch reveal different information, and P-T and P-F both read `pc`, so an approval granted under one `pc` could be used under another.
- The request `_meta`. The gateway removes its own keys and forwards every other key upstream. A client could have a call approved with one `_meta` and resend it with different `_meta`, which the upstream server receives.

The alternative for `_meta` was to forward only an allow-list of keys. That changes what every call forwards, approved or not, and the gateway cannot know which keys an upstream server relies on.

## Decision

`canonical_call_hash(call, arg_labels, control)` hashes the server id, tool, arguments, argument labels, control label, `_meta` and context id. The policy stage passes the call with the gateway's own keys removed from `_meta` (exactly what is forwarded), so the approval id itself and the label blocks are not part of the hash, while every forwarded key is.

## Consequences

A client resending an approved call must send the same forwarded `_meta` and `pc` as the call that was denied; the reference runtime does. Mode B is unaffected in practice: its control label is the context label, which the argument labels already equal.

## Amended 2026-12-22

The hash also leaves out the keys that the relay never forwards: `progressToken` and the keys under `io.modelcontextprotocol/`. This record used to say that a resend with another `progressToken` needs a new approval. Common clients put a new one on every request, so on an open connection no approval could be used. The upstream server does not get these keys, so two calls that differ only in them are the same call to it. Every forwarded key is still in the hash.

## Differs from the original specification?

No.
