"""The upstream seam: one connected MCP server, whatever its transport.

Responsibility: the interface the relay uses to list and call tools on an
upstream server, and the identity facts recorded when it is pinned (executable
and its hash for stdio, URL and TLS certificate fingerprint for HTTP, argument
vector, names of environment variables). Implementations live in
``mcp_relay.transports``. This module must not contain transport code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from mcp_relay.types import JsonObject, JsonValue, ToolDef, ToolResult


@dataclass(frozen=True, slots=True)
class UpstreamIdentity:
    """What a pin records about how a server is reached. Never holds secret values."""

    kind: Literal["stdio", "http", "memory"]
    executable: str | None = None
    executable_sha256: str | None = None
    argv: tuple[str, ...] = ()
    env_names: tuple[str, ...] = ()
    url: str | None = None
    tls_fingerprint_sha256: str | None = None

    def to_json(self) -> JsonObject:
        argv: list[JsonValue] = list(self.argv)
        env_names: list[JsonValue] = [*sorted(self.env_names)]
        return {
            "kind": self.kind,
            "executable": self.executable,
            "executable_sha256": self.executable_sha256,
            "argv": argv,
            "env_names": env_names,
            "url": self.url,
            "tls_fingerprint_sha256": self.tls_fingerprint_sha256,
        }


class Upstream(Protocol):
    """A connected upstream server. Created and closed by the registry."""

    server_id: str

    def identity(self) -> UpstreamIdentity: ...

    async def list_tools(self) -> list[ToolDef]: ...

    async def call_tool(self, name: str, arguments: JsonObject, meta: JsonObject) -> ToolResult: ...

    async def aclose(self) -> None: ...
