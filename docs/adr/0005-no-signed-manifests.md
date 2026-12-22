# 0005: Pinned manifests, not signed manifests

- Status: accepted
- Date: 2026-12-04

## Context

MCP servers do not publish signatures over their tool definitions, and there is no registry key to verify against.

## Decision

The gateway records hashes at initial contact (executable SHA-256 or URL plus TLS fingerprint, argv, environment variable names, per-tool SHA-256 of canonical `name`, `description`, `inputSchema`, `outputSchema`, `annotations`). The operator approves them with `provgate pin approve`. Any later difference blocks the changed tool until re-approval.

## Consequences

This is trust on initial use (TOFU) plus change detection. It does not detect a server that was malicious from the start; the operator's review of the pin is the control for that. We never describe this as signing.

## Differs from the original specification?

No.
