# 0006: No per-host egress allow-list for sandboxed servers

- Status: accepted
- Date: 2026-12-04

## Context

Landlock network rules (ABI 4, Linux 6.7 or later) are per TCP port, not per host. This machine reports Landlock ABI 3 (kernel 6.6, WSL2), so it has no Landlock network rules at all. Host-based filtering inside a network namespace needs root or setuid helpers (slirp4netns, pasta, nftables) that are not installed and cannot be installed without root.

## Decision

Sandbox network policy is binary: `network: none` (a new user and network namespace with only loopback) or `network: host`. No per-host allow-list.

## Consequences

Servers that need the network run without network isolation, with Landlock filesystem rules and rlimits still applied, and the capability table says so.

## Differs from the original specification?

No; the specification already places this out of scope.
