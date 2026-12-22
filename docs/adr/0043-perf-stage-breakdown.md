# 0043: What the latency stage breakdown measures

- Status: accepted
- Date: 2026-12-04

## Context

The specification asks for added latency with a stage breakdown: decode, label, codec, policy, audit append, encode. The gateway is a relay on the MCP SDK. The SDK decodes and encodes MCP messages in the gateway, and it does the same in the bare proxy that sets the floor, so the floor already includes that work.

## Decision

The perf gateway is the production gateway: the real policy engine with Cedar, labelers, codecs, the audit log, the redactor and the pin gate. It runs in front of the no-op server in the gateway's own process, the same arrangement as the floor proxy. Timing hooks wrap the gateway's parts and take no decision. For each call they record:

- `policy`: the pin gate and the policy stage (argument labels, recipients, the kernel, Cedar, the approval check), without the time in the stages after them;
- `label`: the labelling stage (labelers, joins, upstream hints);
- `codec`: reading and writing labels in `_meta` (FIDES, Agent Framework);
- `audit`: `AuditSink.append` (hashing, chaining, queueing; the file write is asynchronous);
- `encode`: the redaction stage, the last change to a result before the relay encodes it.

Time spent in a leaf part (audit, codec) is subtracted from the stage that called it, so nothing is counted twice. `decode` is not reported. Its gateway-only part (turning SDK objects into relay types and back) is not separated from the rest; it is part of the remainder: the added p50 minus the sum of the stage p50s. `perf.json` holds both terms; STATUS.md states the remainder for each transport.

The HTTP gateway runs with its production middleware (Host and Origin checks, bearer token, body limits). The floor proxy has none of it, so their cost is in the added latency.

Labelling a 1 MB result is timed on the labelling stage alone. With a static result label, labelling does not read the content, so the time does not grow with size. Scanning content for secrets is the redaction stage, which is in the per-call breakdown.

## Consequences

The breakdown shows where the gateway's own work goes. It does not explain the remainder, which is mostly SDK and relay overhead outside the stages. Profiling the remainder is listed as follow-up work.

## Differs from the original specification?

Yes, in part: `decode` is not a separate stage, and `encode` means the redaction stage. The reasons are above.
