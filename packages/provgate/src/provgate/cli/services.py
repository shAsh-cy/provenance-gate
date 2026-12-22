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
OPERATOR_TOKEN_ENV = "PROVGATE_TOKEN"  # noqa: S105 - the variable name, not a value
"""The variable the operator client in the wiring module reads its token from."""


class ServicesUnavailableError(Exception):
    """A service a command needs cannot be built or reached. The message says which."""


class WiringMissingError(ServicesUnavailableError):
    """No wiring module is installed to build services from a config."""

    def __init__(self, module: str) -> None:
        super().__init__(f"this installation has no module {module}")


class PortUnavailableError(ServicesUnavailableError):
    """The gateway cannot listen on its address. ``errno`` is None for a port out of range."""

    def __init__(self, host: str, port: int, errno: int | None) -> None:
        super().__init__(f"cannot listen on {netloc(host, port)}")
        self.host = host
        self.port = port
        self.errno = errno


class GatewayError(ServicesUnavailableError):
    """A request to the operator routes of the gateway at ``address`` did not succeed.
    No message holds the token."""

    def __init__(self, address: str, message: str) -> None:
        super().__init__(f"{message} ({address})")
        self.address = address


class TokenMissingError(GatewayError):
    def __init__(self, address: str) -> None:
        super().__init__(address, f"{OPERATOR_TOKEN_ENV} is not set")


class TokenUnusableError(GatewayError):
    """The token holds a character that no token has and no header may carry."""

    def __init__(self, address: str) -> None:
        super().__init__(address, f"{OPERATOR_TOKEN_ENV} is not a token")


class RequestRefusedError(GatewayError):
    """The gateway answered with an HTTP error status and one of its fixed codes."""

    def __init__(self, address: str, status: int, code: str) -> None:
        super().__init__(address, f"HTTP {status} {code}")
        self.status = status
        self.code = code


class GatewayUnreachableError(GatewayError):
    def __init__(self, address: str) -> None:
        super().__init__(address, "nothing accepts the connection")


class GatewayTimeoutError(GatewayError):
    def __init__(self, address: str) -> None:
        super().__init__(address, "no answer in time")


class AnswerTooLargeError(GatewayError):
    def __init__(self, address: str) -> None:
        super().__init__(address, "answer too large")


class NotAGatewayError(GatewayError):
    """What answered did not answer as the gateway's operator routes do."""

    def __init__(self, address: str) -> None:
        super().__init__(address, "not a gateway's answer")


def netloc(host: str, port: int) -> str:
    """``host:port`` as a URL and ``--http`` write it, with brackets around an IPv6 address."""
    bare = host.strip("[]")
    return f"[{bare}]:{port}" if ":" in bare else f"{bare}:{port}"


@dataclass(frozen=True, slots=True)
class AuditVerifyResult:
    records: int
    earliest_invalid: int | None
    """Index of the earliest record that breaks the chain, None when all verify."""
    reason: str | None = None
    """Why verification failed, when it did."""
    head: str | None = None
    """``SEQ:HASH`` of the newest record, for the operator to keep elsewhere."""

    @property
    def ok(self) -> bool:
        return self.earliest_invalid is None and self.reason is None


class PinAdmin(Protocol):
    def statuses(self) -> list[PinStatus]: ...

    def unseen(self) -> list[str]:
        """Servers of the config whose tools no gateway has listed yet."""
        ...

    def approve(self, server_id: str, sha256: str) -> None:
        """Approve the observed manifest only if its SHA-256 is ``sha256``."""
        ...

    def diff(self, server_id: str) -> PinStatus: ...

    def diff_text(self, server_id: str) -> str:
        """Every difference between the approved and observed manifest, as text."""
        ...

    def approved_tool_names(self, server_id: str) -> list[str]: ...


class ClientAdmin(Protocol):
    def add(self, client_id: str, scope: TokenScope) -> str:
        """Issue a token and return it; it is printed once and never stored in clear."""
        ...

    def remove(self, client_id: str) -> bool: ...

    def scope(self, client_id: str) -> TokenScope | None:
        """What the client's token is for; None when there is no such client."""
        ...


class ApprovalAdmin(Protocol):
    @property
    def address(self) -> str:
        """``host:port`` of the gateway that is asked."""
        ...

    def pending(self) -> list[ApprovalRequest]: ...

    def approve(self, approval_id: str) -> ApprovalRequest: ...

    def deny(self, approval_id: str) -> ApprovalRequest: ...


class AuditAdmin(Protocol):
    def verify(self, expected_head: str | None = None) -> AuditVerifyResult:
        """Raises ValueError when ``expected_head`` is not ``SEQ:HASH``."""
        ...

    def tail(self, count: int) -> list[AuditRecord]: ...


class ContextAdmin(Protocol):
    def reset(self, context_id: str) -> bool: ...


class Services(Protocol):
    @property
    def state_path(self) -> Path:
        """``state_dir``, which may not exist yet."""
        ...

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

    def use_gateway(self, host: str, port: int) -> None:
        """Ask the gateway at this loopback address for ``approvals`` and ``contexts``,
        not the one at the config's address."""
        ...

    def serve_stdio(self) -> int: ...

    def serve_http(self, host: str, port: int) -> int: ...


type ServicesFactory = Callable[[Path], Services]


def default_factory(config_path: Path) -> Services:
    """Services from the wiring module. Raises WiringMissingError when it is absent."""
    try:
        module = importlib.import_module(WIRING_MODULE)
    except ModuleNotFoundError as exc:
        if exc.name != WIRING_MODULE:
            raise
        raise WiringMissingError(WIRING_MODULE) from exc
    build = cast(ServicesFactory, module.build_services)
    return build(config_path)
