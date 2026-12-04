# 0023: Labeler parameters live outside the gateway config for now

- Status: accepted (integrated: `labelers:` in GatewayConfig)
- Date: 2026-12-04

## Context

The filesystem, git and email labelers need parameters: trusted filesystem roots, metadata field names, the mailbox owner and a sender allow-list. `GatewayConfig` is a Phase 0 contract with `extra="forbid"` and no place for them, and WS3 may not change it.

## Decision

`provgate.labelers.registry.LabelerSettings` (Pydantic, frozen) holds them, with defaults that trust nothing. The wiring loads them from a separate file (`configs/examples/labelers.yaml`) or passes defaults, and builds the named labelers with `standard_labelers(settings, principal)`. Tool specs name a labeler with `labeler: filesystem`.

## Consequences

Two files to keep in step until the lead adds a `labelers:` section of type `LabelerSettings` to `GatewayConfig`; then this ADR is superseded and the separate file goes away. `provgate doctor` checks that every `labeler:` name is known.

## Overrides the build prompt?

No.
