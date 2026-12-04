"""Benchmark harness: AgentDojo through MCP.

Responsibility: expose AgentDojo suites as MCP servers, run the benchmark rows,
schedule requests within free-tier quotas, compute statistics and write the
JSON artefacts read by the web app. It must not be imported by any other
package.
"""
