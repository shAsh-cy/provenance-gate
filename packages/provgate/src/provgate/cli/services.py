"""What the command line needs from a running or configured gateway.

Responsibility: the ``Services`` Protocol the CLI commands operate on (pins,
client tokens, approvals, audit verification, context control, serving) and
the default factory, which loads ``provgate.gateway.wiring.build_services``
when that module exists. It must not construct concrete services itself.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from provgate.audit.record import AuditRecord
from provgate.gateway.tokens import TokenScope
from provgate.ports import ApprovalRequest, PinStatus

WIRING_MODULE = "provgate.gateway.wiring"


class ServicesUnavailableError(Exception):
    """No wiring module is installed to build services from a config."""


@dataclass(frozen=True, slots=True)
class AuditVerifyResult:
    records: int
    earliest_invalid: int | None
    """Index of the earliest record that breaks the chain, None when all verify."""

    @property
    def ok(self) -> bool:
        return self.earliest_invalid is None


class PinAdmin(Protocol):
    def statuses(self) -> list[PinStatus]: ...

    def approve(self, server_id: str) -> None: ...

    def diff(self, server_id: str) -> PinStatus: ...

    def approved_tool_names(self, server_id: str) -> list[str]: ...


class ClientAdmin(Protocol):
    def add(self, client_id: str, scope: TokenScope) -> str:
        """Issue a token and return it; it is printed once and never stored in clear."""
        ...

    def remove(self, client_id: str) -> bool: ...


class ApprovalAdmin(Protocol):
    def pending(self) -> list[ApprovalRequest]: ...

    def approve(self, approval_id: str) -> ApprovalRequest: ...

    def deny(self, approval_id: str) -> ApprovalRequest: ...


class AuditAdmin(Protocol):
    def verify(self) -> AuditVerifyResult: ...

    def tail(self, count: int) -> list[AuditRecord]: ...


class ContextAdmin(Protocol):
    def reset(self, context_id: str) -> bool: ...


class Services(Protocol):
    @property
    def pins(self) -> PinAdmin: ...

    @property
    def clients(self) -> ClientAdmin: ...

    @property
    def approvals(self) -> ApprovalAdmin: ...

    @property
    def audit(self) -> AuditAdmin: ...

    @property
    def contexts(self) -> ContextAdmin: ...

    def serve_stdio(self) -> int: ...

    def serve_http(self, host: str, port: int) -> int: ...


type ServicesFactory = Callable[[Path], Services]


def default_factory(config_path: Path) -> Services:
    """Services from the wiring module. Raises ServicesUnavailableError when it is absent."""
    try:
        module = importlib.import_module(WIRING_MODULE)
    except ModuleNotFoundError as exc:
        if exc.name != WIRING_MODULE:
            raise
        raise ServicesUnavailableError(WIRING_MODULE) from exc
    build = cast(ServicesFactory, module.build_services)
    return build(config_path)
