# 0008: Mode B context identity

- Status: accepted
- Date: 2026-12-04

## Context

MCP 2026-07-28 is stateless: there is no protocol session to hang a context label on.

## Decision

For a stdio downstream the context is the gateway process lifetime. For an HTTP downstream it is the bearer token issued by `provgate client add`. Contexts have a TTL and LRU bound, and `provgate context reset` clears one.

## Consequences

Two agents sharing a token share a context label, which only makes the policy stricter. Mode B is coarse by design: one untrusted result taints every later consequential call in the context.

## Differs from the original specification?

No.
