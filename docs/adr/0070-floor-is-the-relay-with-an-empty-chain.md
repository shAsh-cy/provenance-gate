# 0070: The latency floor is the relay with an empty interceptor chain

- Status: accepted
- Date: 2026-12-14

## Context

ADR 0009 set the stdio and HTTP floor to a bare MCP SDK passthrough proxy (`provgate_bench.perf.servers proxy`), and ADR 0043 stated the gateway's added latency against it. The gateway is not that proxy plus interceptors: it is `mcp_relay.RelayServer`, which also converts every request and result between SDK models and its own JSON-shaped types (`mcp_relay.wire`: a dump of the request parameters for `_meta`, a dump and rebuild of the upstream result, a validation of the outgoing result) and routes through its registry. That relay work is the same with or without the gateway, but under the old floor it was counted as gateway overhead. The added latency therefore mixed two things: what the gateway does (pin check, policy, labels, codecs, audit, redaction) and what the relay costs over a hand-written proxy.

## Decision

- The stdio and HTTP floor is `RelayServer` with an empty interceptor chain in front of the same no-op server, in the same process (`python -m provgate_bench.perf.servers relay <stdio|http>`). The gateway run differs from it only by the interceptors, the gateway's context resolver and, on HTTP, the gateway's middleware (Host and Origin checks, bearer token, body limits). The added latency is exactly the gateway's work.
- The memory floor is unchanged: the no-op server called in process with no proxy.
- A bare FastMCP proxy (`fastmcp.server.create_proxy` in front of a FastMCP no-op tool with the same result text, `python -m provgate_bench.perf.reference`) is measured on stdio and HTTP and reported as `reference` in `perf.json`, next to the floor and never as it. It answers the question "what would an off-the-shelf proxy cost", not "what does the gateway add".
- The added latency is measured through the gateway exactly as in production. The stage breakdown is measured in a second pass through a gateway built with the timing hooks, so the hooks' own cost (a frame per call and one JSON line written and flushed per call) is not in the added latency. Before this, both came from the timed gateway.
- `perf.json` carries `floor_definition`, a sentence that says what each floor row is.

## Consequences

- Added latency numbers are not comparable with those published before this ADR: the floor now includes the relay's own conversions, and the gateway pass no longer carries the timing hooks. Both changes lower the added latency; neither changes what the gateway does.
- The relay's cost over a hand-written SDK proxy is no longer visible in the budget rows. It can be read from the floor rows against the FastMCP reference, and `bench/perf/attribute_stdio.py` measures it directly.
- The bare SDK proxy stays in `perf/servers.py` for comparisons with earlier numbers, but `make perf` no longer runs it.

## Differs from the original specification?

In part. Section 10 asks for the floor as "(b) a bare FastMCP proxy over stdio" and "(c) over Streamable HTTP". ADR 0009 already replaced FastMCP with the SDK. The floor is now the relay itself, which is what the gateway runs on; the FastMCP proxy is still measured and reported, as a reference.
