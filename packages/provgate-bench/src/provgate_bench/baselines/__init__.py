"""Baselines the benchmark compares Provenance Gate with.

Responsibility: adapters that put third-party defences (a heuristic MCP
gateway, Microsoft Agent Framework's FIDES) in front of the AgentDojo tools
or around the agent. Third-party code that conflicts with the workspace runs
in its own environment under ``packages/provgate-bench/baselines/<name>``.
It must not change the defences it wraps.
"""
