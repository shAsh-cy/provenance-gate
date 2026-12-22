# 0076: Sink arguments have a role, authority or content

- Status: accepted
- Date: 2026-12-21
- Amended: 2026-12-22 (the default approval rule for open-world tools)

## Context

P-T asked every argument of a consequential call to have the sink's required integrity. `check_trusted_action` builds one input per argument and refuses the call if any is below it. So "summarise this file and email the summary to Priya" is refused although the user typed Priya's address, because the body came from the file. ADR 0063 changed only P-F. The oracle at `f3ee279` shows the cost: of 97 user tasks in mode A, 37 are allowed and 50 need approval because of P-T.

## Decision

Each top-level argument of a sink has a role in `ToolSpec.arg_roles`:

- `authority`: it decides where something goes, how much, or what is changed. Recipients, account numbers, amounts, URLs, file paths, permissions, ids of things to change or delete.
- `content`: it is only carried. Body, subject, description.

An argument with no declared role is `authority`. The config refuses a sink whose recipient argument is `content`.

In mode A, P-T requires the sink's integrity of every `authority` argument, of `pc` and of every input that is not a named argument (`_meta`, a label on the whole argument object). It does not require it of `content` arguments. P-F reads every argument, as before. In mode B nothing changes: the choice of the call itself is tainted, so the context label decides.

`pc` still counts, so a call made inside a branch or loop on untrusted data is refused whatever its roles. The decision cache key and the sink digest include the roles.

A call that carries `content` of untrusted origin names those arguments in the decision record, the approval request and their events (`content_args`).

### Amendment: the default approval rule reads authority, not content

This loosens a default approval rule. `approval-open-world-consequential` in `policies/default.cedar` asked for approval when anything in a consequential call to an open-world tool was untrusted. It read `context.integrity`, the lowest integrity over every argument and the control label. A mail tool is open-world, so with that rule in place an untrusted body still needed an approval and the role change had no effect on any open-world sink.

The rule now reads a new attribute, `context.authority_integrity`: the lowest integrity over `pc`, the `authority` arguments and every input that is not a named argument. An undeclared argument counts as authority. In mode B it equals `context.integrity`. `context.integrity` keeps its meaning, so an operator's own rules decide as before.

To restore the old behaviour, write `context.integrity` in place of `context.authority_integrity` in that rule. To keep the default file and ask only for some tools, add a rule of your own:

```cedar
@id("approve-untrusted-content")
@approval("required")
forbid (principal, action == Action::"call", resource)
when { resource.consequential && context.integrity < 1 && !context.approved };
```

### How the gateway reads a label block

The root of a label block is the join of what it covers. In mode A the gateway used to lower every argument's integrity to the root's, so an untrusted body made the recipient untrusted too. Now the root lowers an argument that has its own label only when no labelled argument explains the root's integrity: a root below every entry says that something is untrusted without saying what, and P-T refuses it. An argument without its own label still takes the root's label, and a label on the whole argument object still lowers every argument.

## Consequences

- Risk accepted: untrusted text can reach a recipient the user chose, including a misleading link or a false statement. `docs/THREAT_MODEL.md` states it. The attacker still cannot choose the recipient, the amount or the object.
- The policy ceiling and the goals a worst-case parser reaches are published before and after the change, side by side, with the goals listed if the count rises.
- The roles in `configs/agentdojo/` are reviewed against the tools' meaning by someone who has not seen the results.
- Mutants cover an undeclared role read as `content`, the role check skipped inside a branch, and `content` exempted from P-F.

## Overrides the build prompt?

Yes. Section 3.3 states P-T over every argument label. Iteration 2 changes it.
