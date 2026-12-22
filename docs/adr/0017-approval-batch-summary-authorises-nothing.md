# 0017: A rate-limited approval batch is a notice, not a grant

- Status: accepted
- Date: 2026-12-04

## Context

Approvals are rate limited to `per_minute` prompts per context; excess requests are collapsed into one batch summary request whose `batched` count grows (T6, approval fatigue). The specification does not say what approving that summary means. If approving it authorised the collapsed calls, one click would grant several calls the human never saw, which is the fatigue attack the limit exists to stop.

## Decision

- The rate window is a sliding 60 seconds of monotonic time per context. Only individual prompts count toward `per_minute`; the batch summary is one extra pending request per context.
- A repeated request for a call that already has a pending or approved, unexpired approval in the same context returns that approval and creates no prompt.
- The batch summary carries the latest decision's flow path, the rule `approvals:rate-limit`, the code `APPROVAL_RATE_LIMITED`, empty arguments, and a call hash that no real call can produce. It can be approved or denied, but `consume` always returns false for it. Collapsed calls are refused; the client retries after the window.
- `auto_deny` returns a denied request without holding it and counts it.
- Held requests are bounded by `max_pending` (default 1024, oldest evicted) and dropped one TTL after they expire.

## Consequences

Under an injection that triggers many consequential calls, the human sees at most `per_minute` prompts and one summary per context per minute, and no approval covers more than one exact call.

## Differs from the original specification?

No.
