# 0004: Cedar for operator policy; lattice checks in the kernel

- Status: accepted
- Date: 2026-12-04

## Context

fides-gateway uses Rego through regorus. Operator policy (which tools are consequential, overrides, approval requirements, per-principal rules) needs a policy language. The lattice checks P-T and P-F run on every consequential call.

## Decision

Operator policy is Cedar, evaluated with `cedarpy`, behind a decision cache keyed by `(tool_id, arg_labels, pc_or_context_label, principal)`. Compatibility with fides-gateway is handled at the label wire format (`_meta["com.github.ifc/labels"]`), not by sharing a policy language. P-T and P-F are plain Python in the kernel, not Cedar.

## Consequences

Cedar is analysable and has typed schemas; the cache makes the warm hot path a dictionary lookup. Keeping the lattice checks out of Cedar keeps the trusted core small enough to read in one sitting and avoids an FFI call per decision on a cache miss for the safety-critical part.

## Differs from the original specification?

No.
