# 0003: A JSON plan DSL instead of restricted Python

- Status: accepted
- Date: 2026-12-04

## Context

CaMeL lets the planner write a restricted subset of Python and interprets it. Its authors acknowledge that the interpreter is large and complex, which makes its correctness hard to argue. Our runtime needs static checks before any tool call: variables defined before use, tools in the pin, argument types, loop bounds, and a flow pre-check.

## Decision

Plans are JSON documents validated by `schemas/plan.schema.json`. Node types: `call`, `extract`, `let`, `if`, `for_each` (with a hard iteration cap) and `answer`. No arbitrary expressions, no recursion, no string concatenation outside `answer` templates.

## Consequences

Plans are smaller and statically checkable; the interpreter fits in a few hundred lines and property tests can generate well-typed plans. Cost: plans are less expressive, so some AgentDojo tasks will fail for lack of expressiveness. This is measured as utility in row 7 and reported, not hidden.

## Differs from the original specification?

No.
