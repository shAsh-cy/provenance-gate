"""Small seams the gateway needs from its wiring.

Responsibility: Protocols for collaborators that are not in ``provgate.ports``
(decision ids, call hashing, upstream identity and tool list lookup) and the
default id source. It must not contain gateway behaviour.
"""

from __future__ import annotations

import secrets
from typing import Protocol

from mcp_relay.types import ToolCall, ToolDef
from mcp_relay.upstream import UpstreamIdentity

from provgate.labels import Label
from provgate.ports import ArgLabel


class IdSource(Protocol):
    def new_id(self) -> str:
        """A fresh identifier for a decision."""
        ...


class RandomIds:
    """128-bit random hex identifiers."""

    __slots__ = ()

    def new_id(self) -> str:
        return secrets.token_hex(16)


class CallHasher(Protocol):
    def __call__(self, call: ToolCall, arg_labels: tuple[ArgLabel, ...], control: Label, /) -> str:
        """SHA-256 of canonical (server id, tool, arguments, arg labels, control label,
        ``call.meta``, context id). The gateway passes the call as it is forwarded."""
        ...


class IdentitySource(Protocol):
    def identity(self, server_id: str) -> UpstreamIdentity:
        """How ``server_id`` is reached, as recorded in its pin."""
        ...

    async def list_tools(self, server_id: str) -> list[ToolDef]:
        """The tools ``server_id`` lists now, as the relay's listing would pass them
        to the interceptors. Raises the relay's ``UpstreamError`` on failure."""
        ...
