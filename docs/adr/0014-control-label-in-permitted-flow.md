# 0014: The control label takes part in P-F; open-world sinks need public data

- Status: accepted
- Date: 2026-12-04

## Context

P-F (permitted flow) asks whether every argument's readers include every recipient of a call. The original specification leaves open whether the control label (`pc` in mode A, the context label in mode B) also takes part. A call made inside a branch that tested private data reveals one bit of that data to the recipient (implicit flow): `if balance > 1000: send_email(to=mallory, body="hi")` tells mallory something about the balance even though no argument carries it.

The specification also says a sink with `open_world: true` and no recipient argument "treats its recipients as ANY, so only public or reader-ANY data may flow there". A label with readers ANY can still have confidentiality `user` or `secret` (for example after a fides-gateway decode without our extension), and the fides codec already treats non-public data with readers ANY as maximally confidential.

## Decision

1. P-F checks the control label exactly like an argument label. A denial names it as `pc` or `context` in the decision path.
2. When a call names no recipient and the sink is open-world (either it has no recipient arguments, or none of them is present in the call), the recipients are "anyone". A label may flow there only if its readers are ANY and its confidentiality is `public`.
3. A recipient argument whose value cannot be read (not a string, a URL without a host, an address without a domain) yields the reserved recipient `<unparsed>`, which no reader set names, so only reader-ANY data can flow with it.

`provgate.invariants.permitted_flow_holds` states the same rule independently and the kernel is property-tested against it.

## Consequences

More calls are denied in mode A when a branch tests private data, and in mode B once private data enters a context; these go to approval. Denials never come from P-F for public, reader-ANY data. The rule is stricter than the specification's literal "public or reader-ANY" for open-world sinks: public data whose readers were narrowed, or reader-ANY data marked `user` or `secret`, is refused.

## Differs from the original specification?

Partly: point 2 reads "public or reader-ANY" as "public and reader-ANY", the stricter of the two readings.
