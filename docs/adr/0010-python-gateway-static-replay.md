# 0010: A Python gateway and a static replay site

- Status: accepted
- Date: 2026-12-04

## Context

A Rust gateway would lower per-call latency. A hosted playground would let visitors try live attacks.

## Decision

The gateway is Python, sharing the MCP SDK with the runtime and the bench. The web app is static: pre-recorded traces plus a Live view that talks to a gateway on the visitor's own machine.

## Consequences

The latency budget is stated relative to a measured floor; if the gateway misses it, the stage breakdown shows where. No hosted keys, no hosted untrusted servers.

## Differs from the original specification?

No.
