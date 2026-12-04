"""Small deterministic MCP servers for tests, the bench and demos.

Responsibility: in-repo upstreams with known behaviour (filesystem, mail with
an injected message, fetch with an injected page, a no-op, a rug pull and
forged labels, plus a sandbox probe), each runnable with
``python -m mcp_relay.testservers.<name> [--stdio | --http PORT]``. They are
built with FastMCP, a development dependency. They must stay small, must not
reach the network, and must not be used as production servers.
"""
