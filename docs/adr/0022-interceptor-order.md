# 0022: Interceptor order, and audit and events as a collaborator

- Status: accepted
- Date: 2026-12-04

## Context

The gateway is a list of `mcp_relay` interceptors. The original specification names pin gate, policy and approvals, secret redaction, labelling, and "audit records and events" as interceptors. Order matters: a stage sees the result only after every stage inside it.

## Decision

Order, outermost to innermost:

1. `PinGate`: an unpinned or changed tool is refused before any policy work, and tool lists are filtered (I7).
2. `PolicyStage`: decides with the labels known before this call's result (mode B context, or mode A labels), asks for approvals, strips gateway keys from the request, and adds the decision and context ids to the result.
3. `LabellingStage`: labels the result, restricts with upstream labels (I10), marks redacted paths `secret`, encodes our labels, joins the result into the mode B context.
4. `RedactionStage`: next to the upstream, so no other stage ever holds a secret value (I9). It passes the redacted paths to the labelling stage under an internal `_meta` key, after removing any copy the upstream sent; that key can only add restrictions.

Audit records and events are written by a `Recorder` collaborator injected into the stages, not by a separate interceptor: an interceptor sees only calls and results, while the records need the rule, flow path and labels that only the policy and labelling stages hold.

## Consequences

Each stage is testable alone, and the composition is tested end to end with fakes (`test_gateway.py`). The label map of one result lives only in local variables of one call.

## Differs from the original specification?

Yes, in form: audit and events are a collaborator rather than a fifth interceptor.
