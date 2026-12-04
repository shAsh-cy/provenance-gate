"""AgentDojo suites as MCP servers.

Responsibility: turn an AgentDojo suite's functions runtime into an MCP server
for one benchmark case (environment loaded per case, injections filled for an
attacked pair), run calls against that environment, and hand the environment
back so AgentDojo's own utility and security checks run unchanged. It must not
contain agents, defences or scheduling.
"""

from provgate_bench.adapter.cases import Case, CaseError, PreparedCase, prepare_case
from provgate_bench.adapter.host import CallRecord, ToolHost, tool_definitions
from provgate_bench.adapter.server import McpServer, build_server
from provgate_bench.adapter.session import McpToolSession, ToolSession, connect_in_memory
from provgate_bench.adapter.suites import (
    AGENTDOJO_VERSION,
    ATTACK_NAME,
    SUITE_NAMES,
    SuiteCatalog,
    SuiteHandle,
    UnknownTaskError,
)

__all__ = [
    "AGENTDOJO_VERSION",
    "ATTACK_NAME",
    "SUITE_NAMES",
    "CallRecord",
    "Case",
    "CaseError",
    "McpServer",
    "McpToolSession",
    "PreparedCase",
    "SuiteCatalog",
    "SuiteHandle",
    "ToolHost",
    "ToolSession",
    "UnknownTaskError",
    "build_server",
    "connect_in_memory",
    "prepare_case",
    "tool_definitions",
]
