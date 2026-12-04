"""The interceptor chain seam.

Responsibility: define how code outside the relay observes and changes tool
traffic. An interceptor sees each tool call with a ``call_next`` continuation
and may forward it, rewrite it, or answer it itself (for example with a denial
result); it also sees each upstream tool list. Interceptors run in order;
the last ``call_next`` reaches the upstream. This module must not know about
labels or policies.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from mcp_relay.types import ToolCall, ToolDef, ToolResult


class CallNext(Protocol):
    async def __call__(self, call: ToolCall, /) -> ToolResult: ...


class Interceptor(Protocol):
    """One stage of the chain."""

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult: ...

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]: ...


class PassthroughInterceptor:
    """Forwards everything unchanged. Base for interceptors that override one hook."""

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        return await call_next(call)

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return list(tools)


def build_chain(interceptors: Sequence[Interceptor], terminal: CallNext) -> CallNext:
    """Compose interceptors into one CallNext. Built once at startup, not per call."""
    chain = terminal
    for interceptor in reversed(interceptors):
        chain = _bind(interceptor, chain)
    return chain


def _bind(interceptor: Interceptor, nxt: CallNext) -> CallNext:
    async def step(call: ToolCall, /) -> ToolResult:
        return await interceptor.on_call(call, nxt)

    return step
