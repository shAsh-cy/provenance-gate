# 0060: Check the pin at call time, with a bounded list age

- Status: accepted
- Date: 2026-12-14

## Context

The pin gate compared an upstream's tool definitions with the approved pin only when a client sent `tools/list`, and cached the result per server until the next listing. A server that changed a tool's description or schema after the client's last listing kept receiving calls for that tool until the client listed again, which a client may never do (`docs/STATUS.md`, open problems, found by the benchmark review). I7 ("a changed tool definition is never callable before re-approval") held only against what the gateway had observed, not against what the server served.

The tool definitions listed to clients were the upstream's own objects, passed through only when their hash matched the pin. With every pinned field hashed they were equal to the approved ones, but the gateway's guarantee rested on that equality rather than on serving the pin.

## Decision

- `tools/list` answers with the definitions from the approved pin (`PinStore.approved_tools`), redacted as before (ADR 0054), for tools whose upstream definition matches the pin. The upstream's definitions are recorded as the observation and never sent to the client.
- A new config field `pin_ttl_seconds` (default 30, at least 0) bounds the age of the upstream list behind a forwarded call. On every `tools/call`, the pin gate takes the time the call arrived on the monotonic clock. If no listing made at call time began at most `pin_ttl_seconds` before that, it lists the server again (`IdentitySource.list_tools`, which uses the registry's bounded, de-duplicated listing) and observes the result with the pin store before deciding. With 0, every call lists the server. Client `tools/list` responses still update the status but do not count as fresh, because the gateway does not know when the server produced them. (Amended 2026-12-14.) Listings, client and call-time, may overlap and complete out of order: a client listing that began before a change could complete after a call-time listing saw the change, and reset the tool to callable for up to `pin_ttl_seconds` after that call-time listing. The relay's registry now records when each listing began (`mcp_relay.registry.listing_started`, on the gateway's monotonic clock) and the pin gate keeps the start of the last applied listing per server. A listing that began no earlier replaces it. Any other listing, and a client listing whose start is unknown, may block a tool but never unblock one: a tool it would make callable keeps the definition of the last applied listing, so a tool it adds or changes is still blocked. A re-approval still takes effect on the next listing or blocked call, since the last applied listing is checked against the store again.
- Listings for one server are serialised by a lock; a call that waited reuses the listing that finished while it waited if that listing began within its own bound.
- If the listing differs from the pin, the call is refused with the existing codes (`PG_TOOL_CHANGED`, or `PG_TOOL_NOT_PINNED` for an identity change or an unknown tool), the status change is audited as a `pin` record, and the refusal is audited and published as a `decision` with rule `pin:changed` or `pin:not-pinned` and no labels. Every pin gate refusal is now recorded this way; before, refusals left no decision record.
- If the listing fails, the call fails with the relay's upstream error and is not forwarded.
- I7 is stated in two parts in `provgate/invariants.py`: against what the gateway observed (unchanged), and against what the upstream serves: a call that reaches the pin gate more than `pin_ttl_seconds` after the upstream began to list a changed definition is never forwarded.

## Consequences

The window is exact on the gateway's clock: a forwarded call is preceded by a listing that began at most `pin_ttl_seconds` before the call arrived and matched the pin. A change the server makes inside that window, or makes to how it executes a tool without changing what it lists, is not caught; the second is out of reach of any pin. With the default, a busy gateway lists each server at most about once per 30 s, plus once after each restart; with 0, one listing per call, serialised per server.

The property test `tests/test_pin_freshness.py::test_no_call_reaches_a_changed_tool_more_than_pin_ttl_after_the_change` drives the gate with a manual clock, an upstream whose tool changes between calls or during a listing, listings that take time, and client listings in between, for `pin_ttl` of 0, 0.5, 5 and 30 s; it checks the predicate for every call, that calls are forwarded while nothing changed, and that with 0 no call made after a change is forwarded. Recording the listing time at its end instead of its start makes it fail. (Amended 2026-12-14.) Client listings are also modelled as a start, which takes the definition then served, and a completion, as separate steps interleaved with changes and calls. The 5,000-example run found a late client listing that reopened a changed tool; that sequence is kept as an explicit example so every profile runs it, and `test_a_late_client_listing_does_not_reopen_a_changed_tool` states it directly.

## Overrides the build prompt?

No. Section 3.6 asks that any later difference blocks the changed tool; this bounds how much later the difference is seen.
