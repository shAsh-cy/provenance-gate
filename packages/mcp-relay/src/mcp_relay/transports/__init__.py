"""Upstream transports: in memory, stdio (optionally sandboxed) and Streamable HTTP.

Responsibility: re-export the three ``Upstream`` implementations, and
``end_processes`` for a program that is about to end. Each module
holds one transport; this package must not contain routing or interception.
"""

from mcp_relay.transports._process import end_processes
from mcp_relay.transports.http import HttpUpstream
from mcp_relay.transports.memory import InMemoryUpstream
from mcp_relay.transports.stdio import StdioUpstream

__all__ = ["HttpUpstream", "InMemoryUpstream", "StdioUpstream", "end_processes"]
