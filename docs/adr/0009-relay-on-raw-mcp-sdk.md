# 0009: Build the relay on the MCP SDK low-level Server and Client, not on a FastMCP proxy

- Status: accepted
- Date: 2026-12-04

## Context

The original specification assumed the gateway would be a FastMCP 4 proxy (`create_proxy`) with middleware hooks, and asked for a measurement before anything was built on it: if FastMCP adds more than 1 ms at p50 over a raw SDK client and server for a no-op tool, choose between them.

Installed versions: `fastmcp` 4.2.7, `mcp` 2.3.0 (protocol 2026-07-28 with handshake-era fallback), Python 3.13.18. `make spike` (`bench/perf/spike_passthrough.py`) calls a no-op tool 500 times per run after 50 warm-up calls, 5 runs, and reports the median of the per-run p50 and p99. Results on the build machine (WSL2, 6 cores), in microseconds, median of 5 runs (raw numbers in `bench/perf/spike.json`):

| Transport | Implementation | Direct p50 | Through proxy p50 | Added by proxy |
|---|---|---|---|---|
| in memory | MCP SDK low-level | 212.6 | 476.0 | 263.4 |
| in memory | FastMCP | 1991.9 | 6414.8 | 4422.9 |
| stdio | MCP SDK low-level | 2269.5 | 2311.1 | 41.6 |
| stdio | FastMCP | 3238.1 | 8512.0 | 5273.9 |
| Streamable HTTP | MCP SDK low-level | 3511.4 | 3623.7 | 112.3 |
| Streamable HTTP | FastMCP | 4473.0 | 7543.3 | 3070.3 |

FastMCP's proxy adds 3.1 to 5.3 ms at p50 over FastMCP direct, and its direct path is itself 1 to 1.8 ms slower than the SDK's. The threshold in the specification is 1 ms.

## Decision

`mcp_relay` is built on the MCP SDK 2 low-level `mcp.server.Server` (constructor-registered `on_list_tools` and `on_call_tool` handlers, `streamable_http_app`, `stdio_server`) and `mcp.Client` (in-process `Server`, `StdioServerParameters`, URL). The interceptor chain is our own `Interceptor` Protocol (`mcp_relay.interceptor`), not FastMCP middleware. FastMCP is used only for the small in-repo test servers, where its decorator API keeps them short, and is a development dependency.

## Consequences

- The gateway's latency budget is stated against the SDK proxy floor, which is what the gateway is.
- We write list and call forwarding ourselves (about a hundred lines) instead of getting it from `create_proxy`. Only the tools capability is relayed and intercepted. Resources and prompts are not relayed in this version (amended during integration: forwarding them unlabelled would open a channel around the label checks, and no benchmark task needs them).
- The stdio floor is dominated by the Python client's per-message cost (about 2.3 ms for a round trip), not by the proxy hop; this is recorded with the floor in `docs/STATUS.md`.

## Differs from the original specification?

Yes: the specification names FastMCP proxying as the base. The measurement it asked for shows FastMCP over the 1 ms threshold, so the relay uses the SDK directly, as the specification's own rule allows.
