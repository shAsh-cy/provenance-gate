# 0013: The decision cache key includes recipients, the sink spec hash and the approval flag

- Status: accepted
- Date: 2026-12-04

## Context

The original specification keys the policy decision cache by `(tool_id, arg_labels, pc_or_context_label, principal)`. P-F (permitted flow) depends on the recipients of the call, which come from argument values (`$.to`, `$.channel`, the host of `$.url`), not from labels. With that key, a decision allowing `send_email(to=alice)` would be served from cache for `send_email(to=mallory)` with the same labels. That is a soundness flaw in the specification.

## Decision

The cache key is the canonical tuple `(server_id, tool, sink spec hash, sorted arg labels including readers, control label, sorted recipients, principal)`. Approval is never cached: an approved call is checked against the approval broker on every call. The cache is an LRU bounded by `policy.cache_size`.

## Consequences

Fewer cache hits when recipients vary; still a dictionary lookup on a hit. Mutant 11 (key omits readers) remains a meaningful test; a property test also checks that varying only recipients can change the decision.

## Differs from the original specification?

Yes: section 3.3's cache key, which is unsound for P-F.
