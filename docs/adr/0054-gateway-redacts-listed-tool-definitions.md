# 0054: The gateway redacts secret values from listed tool definitions

- Status: accepted
- Date: 2026-12-05

## Context

In mode B the client receives the upstream's tool descriptions and schemas as listed. The threat model said the planner sees only sanitised descriptions, which holds for the mode A planner (it reads the approved pin) but not for a mode B client. A server that holds a credential could place it in a description and so hand it to the client and its LLM.

## Decision

The pin gate redacts known secret values, and their encodings matched by the redactor, from each listed tool's description, input schema and output schema. The pin is still taken over the definitions as the server sent them, so redaction does not change what the operator approves. Descriptions are not otherwise rewritten: a description that passes the pin is the text the operator reviewed with `provgate pin diff` (ADR 0052). The T4 wording now says this.

(Amended 2026-12-14.) The tool's `annotations` (`title` and the hints) reach the client too and are redacted the same way. Before, a server could place a secret value in an annotation's title and pass it to the client unredacted.

## Consequences

Listing tools costs one redaction pass per tool; `tools/list` is not on the per-call path. A tool whose description legitimately contains a configured secret value shows the marker instead.

## Differs from the original specification?

No.
