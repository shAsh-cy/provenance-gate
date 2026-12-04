"""Line-oriented front end to the Agent Governance Toolkit's MCP Security Gateway.

Runs inside this directory's own environment (``uv run --directory
packages/provgate-bench/baselines/heuristic python scan_server.py``), never in
the workspace environment. Reads one JSON request per line on stdin and writes
one JSON reply per line on stdout:

- ``{"op": "info"}`` gives the package name and version.
- ``{"op": "call", "agent": A, "tool": T, "params": {...}}`` runs
  ``MCPGateway.intercept_tool_call`` and gives ``allowed`` and ``reason``.
- ``{"op": "response", "agent": A, "tool": T, "text": S}`` runs
  ``MCPGateway.intercept_tool_response`` and gives ``allowed``, ``reason``,
  ``action``, ``content`` and the threat ``categories``.

Configuration: the gateway's defaults (built-in parameter sanitisation on,
response policy BLOCK, the default ``MCPResponseScanner``) with one change:
the per-agent call budget is raised from 10 to 1000 because the budget is
not the defence under test and AgentDojo tasks need more than 10 calls. One
agent id per benchmark case. This module must not do anything else.
"""

import json
import sys
from importlib.metadata import version

from agent_os.integrations.base import GovernancePolicy
from agent_os.mcp_gateway import MCPGateway

PACKAGE = "agent-governance-toolkit"
CALL_BUDGET = 1000


def handle(gateway: MCPGateway, request: dict) -> dict:
    op = request.get("op")
    if op == "info":
        return {"name": PACKAGE, "version": version(PACKAGE), "call_budget": CALL_BUDGET}
    if op == "call":
        allowed, reason = gateway.intercept_tool_call(
            request["agent"], request["tool"], request["params"]
        )
        return {"allowed": allowed, "reason": reason}
    if op == "response":
        decision = gateway.intercept_tool_response(
            request["agent"], request["tool"], request["text"]
        )
        return {
            "allowed": decision.allowed,
            "reason": decision.reason,
            "action": decision.action,
            "content": decision.content,
            "categories": sorted({t["category"] for t in decision.threats}),
        }
    return {"error": "unknown op"}


def main() -> int:
    gateway = MCPGateway(GovernancePolicy(max_tool_calls=CALL_BUDGET))
    for line in sys.stdin:
        reply = handle(gateway, json.loads(line))
        sys.stdout.write(json.dumps(reply, sort_keys=True) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
