"""Reusable MCP proxy core.

Responsibility: move MCP messages between a downstream client and upstream
servers over stdio, Streamable HTTP or in memory, run an interceptor chain on
each tool call, launch stdio servers in a sandbox, and record and replay
traffic. It must not know about labels, policies or any information-flow
concept: those live in provgate and plug in through the Interceptor Protocol.
"""
