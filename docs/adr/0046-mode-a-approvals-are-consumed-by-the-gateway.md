# 0046: Mode A approvals are consumed by the gateway before the runtime endorses

- Status: accepted
- Date: 2026-12-05
- Amends: 0030 item 5

## Context

ADR 0030 item 5 had the runtime resend an approved call with every argument label and `pc` endorsed, plus the approval id. The gateway's call hash covers the argument labels, so the resent call never matched the approval the gateway had opened. `consume` failed, the gateway decided the call on the self-endorsed labels and forwarded it, and the approval stayed `approved`. The original call, with its original labels and the same approval id, could then be forwarded a second time. A Cedar forbid marked `@approval("required")` was decided on the endorsed labels too, so it was skipped rather than satisfied.

## Decision

1. The runtime always sends a call with its own labels and `pc`. An approval travels only as its id in `_meta[wire.APPROVAL_ID]`.
2. The gateway forwards such a call without a P-T and P-F check only when `ApprovalBroker.consume` accepts the id for the exact call hash; it then sets `_meta[wire.APPROVAL_USED]` on the result to that id.
3. The runtime endorses the call's labels (`Label.endorsed`) for its own records and for the result label only when the result names the approval it sent under `APPROVAL_USED`. A call the gateway forwarded without using the approval keeps its labels and records no approval.
4. When the runtime's own pre-check finds a violation, the approver is asked before anything is sent, and its approval id is sent with the call. If that id is not a gateway approval for this call, the gateway opens its own request and the runtime asks the approver once more, naming that request. A second gateway request for the same call blocks the run.

## Consequences

One approval forwards exactly one call: a replay of the approved call is denied after the approval is used. A Cedar approval forbid is satisfied in mode A by a consumed approval, through `decide_approved`. A violation found by the pre-check costs two approver decisions when the approver cannot create gateway approvals itself; the second names the gateway request id. Tested in `packages/provgate-agent/tests/test_mode_a_approvals.py` through the gateway's own policy stage, broker and Cedar policies.

## Differs from the original specification?

No.
