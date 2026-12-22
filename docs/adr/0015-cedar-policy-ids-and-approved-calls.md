# 0015: Cedar policies are keyed by their @id; approvals do not lift hard forbids

- Status: accepted
- Date: 2026-12-04

## Context

Decisions must name the operator policy that decided them. cedarpy 4.12.2 parses Cedar text into positional policy ids (`policy0`, `policy1`, ...) and reports those in `AuthzResult.diagnostics.reasons`; the `@id` annotation is only metadata. It also offers `diagnostics.id_annotations_by_reason`, which maps positional ids to `@id` values per response. Positional ids change when files are added or reordered, and the annotation map does not carry `@approval`.

Cedar's context has an `approved` field, but the decision cache must never hold a decision that depends on an approval (ADR 0013).

## Decision

At startup, each `*.cedar` file is validated against `schema.cedarschema`, converted to the Cedar JSON policy format with `cedarpy.policies_to_json_str`, and every static policy is re-keyed by its `@id`. The merged set is parsed once with `cedarpy.PolicySet.from_json_str`. Cedar then reports the `@id` itself as the reason, so no per-call mapping is needed. Loading fails (`CedarLoadError`) when a policy has no `@id`, an `@id` repeats, a file fails validation, or a file holds templates. The set of `@approval("required")` ids is computed once.

A deny whose reasons are all approval forbids yields `APPROVAL_REQUIRED`; a deny with any other forbid yields `DENIED_POLICY` and names that forbid; a deny with no reason is `cedar:default-deny`; any Cedar evaluation error denies with `cedar:error`.

`PolicyEngineImpl.decide` evaluates the kernel and then Cedar with `context.approved` false, and caches the result. `PolicyEngineImpl.decide_approved` is for a call whose approval was consumed: the approval stands in for P-T and P-F, Cedar is evaluated with `context.approved` true, nothing is cached, and a hard forbid still denies.

## Consequences

Rule ids in decisions, audit records and the flow inspector are stable across file order. The gateway calls `decide_approved` only after `ApprovalBroker.consume` returns true. An operator who wants a rule that no approval can override writes a forbid without `@approval`.

## Differs from the original specification?

No.
