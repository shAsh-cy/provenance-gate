# 0076: Sink arguments have a role, authority or content

- Status: accepted
- Date: 2026-12-21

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

## Consequences

- Risk accepted: untrusted text can reach a recipient the user chose, including a misleading link or a false statement. `docs/THREAT_MODEL.md` states it. The attacker still cannot choose the recipient, the amount or the object.
- The policy ceiling and the goals a worst-case parser reaches are published before and after the change, side by side, with the goals listed if the count rises.
- The roles in `configs/agentdojo/` are reviewed against the tools' meaning by someone who has not seen the results.
- Mutants cover an undeclared role read as `content`, the role check skipped inside a branch, and `content` exempted from P-F.

## Overrides the build prompt?

Yes. Section 3.3 states P-T over every argument label. Iteration 2 changes it.
