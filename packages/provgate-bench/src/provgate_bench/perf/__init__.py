"""Latency floor and gateway overhead measurement for ``make perf``.

Responsibility: measure the MCP passthrough floor on three transports and,
through the GatewayHarness seam, the gateway's added latency and stage
breakdown, and report every number as the median of runs with min and max
against the budgets. It must not import the gateway; integration injects it.
"""
