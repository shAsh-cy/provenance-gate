"""Construct the running gateway from a config file.

Responsibility: the one place that knows the concrete classes behind every
port: the relay's transports and registry, the policy engine, the approval
broker, the pin store, the audit log, the token store, the secrets file and
the standard labelers. It resolves paths in the config relative to the
config file, resolves ``secret://`` handles at spawn time, and builds the
``Services`` the CLI operates on. It must not hold policy logic, label
anything or decide a call; everything it builds is a collaborator of
:class:`provgate.gateway.app.Gateway`.

Operator control of a running gateway (approvals, context resets) goes
through the gateway's HTTP operator routes with an operator token, also when
the MCP side is served on stdio (ADR 0041).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import uvicorn
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.sandbox.spec import RLimitSpec, SandboxSpec
from mcp_relay.server import RelayServer
from mcp_relay.transports import HttpUpstream, StdioUpstream
from mcp_relay.types import JsonObject, JsonValue, ToolCall, ToolDef
from mcp_relay.upstream import Upstream, UpstreamIdentity
from starlette.applications import Starlette
from starlette.requests import Request

from provgate.approvals.broker import ApprovalBrokerImpl, canonical_call_hash
from provgate.audit.anchor import Head, anchor_key
from provgate.audit.record import AuditRecord
from provgate.audit.writer import AuditLog, read_tail, verify_dir
from provgate.cli.services import AuditVerifyResult, ServicesUnavailableError
from provgate.clock import SystemClock
from provgate.config import GatewayConfig, HttpTransport, ServerConfig, StdioTransport
from provgate.gateway.app import Gateway
from provgate.gateway.events import EventBus
from provgate.gateway.labeljson import parse_label
from provgate.gateway.seams import RandomIds
from provgate.gateway.tokens import TokenScope, TokenStore, load_or_create_key
from provgate.labelers.registry import standard_labelers
from provgate.labels import Label
from provgate.pins.store import PinStoreImpl
from provgate.policy.engine import PolicyEngineImpl
from provgate.ports import ApprovalRequest, ArgLabel, Decision, FlowStep, PinStatus
from provgate.secrets.redactor import Redactor
from provgate.secrets.store import SecretStore, is_handle
from provgate.storage import FileStore

VERSION = "0.1.0"
OPERATOR_TOKEN_ENV = "PROVGATE_TOKEN"  # noqa: S105 - the variable name, not a value


# ---- paths and secrets ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Loaded:
    """A validated config and the directory its relative paths are resolved from."""

    config: GatewayConfig
    root: Path

    def path(self, value: str) -> Path:
        candidate = Path(value).expanduser()
        return candidate if candidate.is_absolute() else self.root / candidate

    @property
    def state_dir(self) -> Path:
        directory = self.path(self.config.state_dir)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        return directory

    def secrets(self) -> SecretStore | None:
        name = self.config.secrets_file
        return None if name is None else SecretStore(self.path(name))


def load(config_path: Path) -> Loaded:
    path = config_path.expanduser().resolve()
    return Loaded(GatewayConfig.load(path), path.parent)


def _resolve(values: Mapping[str, str], secrets: SecretStore | None) -> dict[str, str]:
    if secrets is None:
        if any(is_handle(v) for v in values.values()):
            raise ServicesUnavailableError("secret:// handle used but no secrets_file is set")
        return dict(values)
    return secrets.resolve_all(values)


# ---- upstreams --------------------------------------------------------------------


def sandbox_spec(loaded: Loaded, transport: StdioTransport) -> SandboxSpec:
    """The launcher spec for a stdio server: paths resolved, secret handles resolved."""
    env = _resolve(transport.env, loaded.secrets())
    box = transport.sandbox
    limits = box.rlimits
    return SandboxSpec(
        mode=box.mode,
        network=box.network,
        read_only=tuple(str(loaded.path(p)) for p in box.read_only),
        read_write=tuple(str(loaded.path(p)) for p in box.read_write),
        rlimits=RLimitSpec(
            limits.address_space_mb,
            limits.open_files,
            limits.processes,
            limits.cpu_seconds,
            limits.file_size_mb,
        ),
        env=tuple(sorted(env.items())),
    )


def _stdio(loaded: Loaded, server: ServerConfig, transport: StdioTransport) -> Upstream:
    cwd = None if transport.cwd is None else str(loaded.path(transport.cwd))
    return StdioUpstream(
        server.id,
        transport.command,
        transport.args,
        cwd,
        sandbox=sandbox_spec(loaded, transport),
    )


def _http(loaded: Loaded, server: ServerConfig, transport: HttpTransport) -> Upstream:
    """Every TLS connection must present the certificate in the approved pin, when
    there is one, before the headers are sent (ADR 0061)."""
    headers = _resolve(transport.headers, loaded.secrets())
    pins = PinStoreImpl(FileStore(loaded.state_dir / "pins"))
    return HttpUpstream(
        server.id,
        transport.url,
        headers,
        transport.timeout_seconds,
        approved_fingerprint=partial(pins.approved_certificate, server.id),
    )


def build_upstream(loaded: Loaded, server: ServerConfig) -> Upstream:
    transport = server.transport
    if isinstance(transport, StdioTransport):
        return _stdio(loaded, server, transport)
    return _http(loaded, server, transport)


class RegistryIdentities:
    """``IdentitySource`` over the relay's registry."""

    __slots__ = ("_registry",)

    def __init__(self, registry: UpstreamRegistry) -> None:
        self._registry = registry

    def identity(self, server_id: str) -> UpstreamIdentity:
        return self._registry.get(server_id).identity()

    async def list_tools(self, server_id: str) -> list[ToolDef]:
        return await self._registry.fetch(server_id)


def call_hasher(call: ToolCall, arg_labels: tuple[ArgLabel, ...], control: Label, /) -> str:
    return canonical_call_hash(call, arg_labels, control)


class GatewayContexts:
    """The relay's context resolver: one id per process on stdio, the client on HTTP."""

    __slots__ = ("_gateway",)

    def __init__(self, gateway: Gateway) -> None:
        self._gateway = gateway

    def __call__(self, request: Request | None, /) -> str:
        if request is None:
            return self._gateway.stdio_context_id
        return self._gateway.http_context_id(request.scope)


# ---- the running gateway ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Stack:
    """A gateway, the relay in front of it and the resources to close."""

    loaded: Loaded
    gateway: Gateway
    relay: RelayServer
    audit: AuditLog

    def close(self) -> None:
        self.gateway.close()
        self.audit.close()


def _audit_key(loaded: Loaded) -> bytes:
    return anchor_key(load_or_create_key(loaded.state_dir / "server.key"))


def _tokens(loaded: Loaded, clock: SystemClock) -> TokenStore:
    state = loaded.state_dir
    return TokenStore(FileStore(state / "clients"), load_or_create_key(state / "server.key"), clock)


def build_stack(loaded: Loaded) -> Stack:
    config, clock = loaded.config, SystemClock()
    secrets = loaded.secrets()
    upstreams = [build_upstream(loaded, s) for s in config.servers]
    registry = UpstreamRegistry(upstreams, monotonic=clock.monotonic)
    audit = AuditLog(loaded.state_dir / "audit", config.audit, clock, anchor_key=_audit_key(loaded))
    gateway = Gateway(
        config,
        policy=PolicyEngineImpl.from_config(config, loaded.root),
        approvals=ApprovalBrokerImpl(clock, config.approvals),
        pins=PinStoreImpl(FileStore(loaded.state_dir / "pins")),
        audit=audit,
        identities=RegistryIdentities(registry),
        call_hasher=call_hasher,
        redactor=Redactor(() if secrets is None else secrets.values()),
        tokens=_tokens(loaded, clock),
        labelers=standard_labelers(config.labelers, config.principal),
        clock=clock,
        ids=RandomIds(),
        events=EventBus(clock),
        version=VERSION,
    )
    relay = RelayServer(registry, gateway.interceptors(), GatewayContexts(gateway), version=VERSION)
    return Stack(loaded, gateway, relay, audit)


def _on_port(loaded: Loaded, host: str, port: int) -> Loaded:
    http = loaded.config.http.model_copy(update={"host": host, "port": port})
    return Loaded(loaded.config.model_copy(update={"http": http}), loaded.root)


def _operator_app(gateway: Gateway) -> Starlette:
    return Starlette(routes=gateway.routes(), middleware=gateway.middleware())


async def _operator_server(gateway: Gateway, host: str, port: int) -> None:
    config = uvicorn.Config(
        _operator_app(gateway), host=host, port=port, log_level="warning", lifespan="off"
    )
    server = uvicorn.Server(config)
    try:
        await server.serve()
    except (OSError, SystemExit):
        print(f"provgate: operator API not available on {host}:{port}", file=sys.stderr)


async def _serve_stdio(stack: Stack) -> None:
    http = stack.loaded.config.http
    operator = asyncio.create_task(_operator_server(stack.gateway, http.host, http.port))
    try:
        await stack.gateway.serve_stdio(stack.relay)
    finally:
        operator.cancel()
        with suppress(asyncio.CancelledError):
            await operator


# ---- services for the CLI -------------------------------------------------------------


class PinAdminImpl:
    __slots__ = ("_pins",)

    def __init__(self, pins: PinStoreImpl) -> None:
        self._pins = pins

    def statuses(self) -> list[PinStatus]:
        return self._pins.servers()

    def approve(self, server_id: str, sha256: str) -> None:
        self._pins.approve(server_id, sha256)

    def diff(self, server_id: str) -> PinStatus:
        return self._pins.status(server_id)

    def diff_text(self, server_id: str) -> str:
        return self._pins.diff_text(server_id)

    def approved_tool_names(self, server_id: str) -> list[str]:
        return sorted(tool.name for tool in self._pins.approved_tools(server_id))


class AuditAdminImpl:
    __slots__ = ("_dir", "_key")

    def __init__(self, directory: Path, key: bytes) -> None:
        self._dir = directory
        self._key = key

    def verify(self, expected_head: str | None = None) -> AuditVerifyResult:
        expected = None if expected_head is None else Head.parse(expected_head)
        result = verify_dir(self._dir, self._key, expected)
        return AuditVerifyResult(
            result.records_checked,
            result.bad_index,
            None if result.ok else result.reason,
            None if result.head is None else result.head.text(),
        )

    def tail(self, count: int) -> list[AuditRecord]:
        return read_tail(self._dir, count)


class OperatorClient:
    """Approvals and context resets on a running gateway, over its operator routes."""

    __slots__ = ("_base", "_token")

    def __init__(self, host: str, port: int, token: str | None) -> None:
        self._base = f"http://{host}:{port}"
        self._token = token

    def _send(self, method: str, path: str) -> JsonObject:
        if not self._token:
            raise ServicesUnavailableError(f"set {OPERATOR_TOKEN_ENV} to an operator token")
        request = urllib.request.Request(  # noqa: S310 - loopback URL built from config
            self._base + path,
            method=method,
            headers={"Authorization": f"Bearer {self._token}"},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
                body: JsonObject = json.loads(response.read())
        except (urllib.error.URLError, OSError) as exc:
            raise ServicesUnavailableError(f"gateway operator API at {self._base}") from exc
        return body

    def pending(self) -> list[ApprovalRequest]:
        items = self._send("GET", "/approvals").get("approvals")
        if not isinstance(items, list):
            return []
        return [_approval(item) for item in items if isinstance(item, dict)]

    def approve(self, approval_id: str) -> ApprovalRequest:
        return _approval(self._send("POST", f"/approvals/{approval_id}/approve"))

    def deny(self, approval_id: str) -> ApprovalRequest:
        return _approval(self._send("POST", f"/approvals/{approval_id}/deny"))

    def reset(self, context_id: str) -> bool:
        return self._send("POST", f"/contexts/{context_id}/reset").get("existed") is True


_STATUSES: frozenset[str] = frozenset({"pending", "approved", "denied", "expired", "used"})


def _text(item: JsonObject, key: str) -> str:
    value = item.get(key)
    return value if isinstance(value, str) else ""


def _number(item: JsonObject, key: str) -> float:
    value = item.get(key)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _path(value: JsonValue) -> tuple[FlowStep, ...]:
    """The flow path of an approval; malformed steps are skipped."""
    steps: list[FlowStep] = []
    for step in value if isinstance(value, list) else []:
        if not isinstance(step, dict):
            continue
        try:
            label = parse_label(step.get("label"))
        except ValueError:
            continue
        steps.append(FlowStep(_text(step, "source"), label, _text(step, "reason")))
    return tuple(steps)


def _approval(item: JsonObject) -> ApprovalRequest:
    """An approval as the operator routes describe it; fields not sent are left empty."""
    arguments = item.get("arguments")
    status = _text(item, "status")
    return ApprovalRequest(
        approval_id=_text(item, "approval_id"),
        call_hash=_text(item, "call_hash"),
        context_id=_text(item, "context_id"),
        server_id=_text(item, "server"),
        tool=_text(item, "tool"),
        arguments=arguments if isinstance(arguments, dict) else {},
        decision=Decision(allowed=False, rule=_text(item, "rule"), path=_path(item.get("path"))),
        created_at=_number(item, "created_at"),
        expires_at=_number(item, "expires_at"),
        status=status if status in _STATUSES else "denied",  # type: ignore[arg-type]
        batched=int(_number(item, "batched")),
    )


class ClientAdminImpl:
    __slots__ = ("_tokens",)

    def __init__(self, tokens: TokenStore) -> None:
        self._tokens = tokens

    def add(self, client_id: str, scope: TokenScope) -> str:
        return self._tokens.add(client_id, scope)

    def remove(self, client_id: str) -> bool:
        return self._tokens.remove(client_id)


class ConfiguredServices:
    """``Services`` for one config file. Builds the running stack only to serve."""

    def __init__(self, loaded: Loaded) -> None:
        self._loaded = loaded
        http = loaded.config.http
        self._operator = OperatorClient(http.host, http.port, os.environ.get(OPERATOR_TOKEN_ENV))

    @property
    def pins(self) -> PinAdminImpl:
        return PinAdminImpl(PinStoreImpl(FileStore(self._loaded.state_dir / "pins")))

    @property
    def clients(self) -> ClientAdminImpl:
        return ClientAdminImpl(_tokens(self._loaded, SystemClock()))

    @property
    def approvals(self) -> OperatorClient:
        return self._operator

    @property
    def audit(self) -> AuditAdminImpl:
        return AuditAdminImpl(self._loaded.state_dir / "audit", _audit_key(self._loaded))

    @property
    def contexts(self) -> OperatorClient:
        return self._operator

    def serve_stdio(self) -> int:
        stack = build_stack(self._loaded)
        try:
            asyncio.run(_serve_stdio(stack))
        finally:
            stack.close()
        return 0

    def serve_http(self, host: str, port: int) -> int:
        stack = build_stack(_on_port(self._loaded, host, port))
        try:
            uvicorn.run(stack.gateway.http_app(stack.relay), host=host, port=port)
        finally:
            stack.close()
        return 0


def build_services(config_path: Path) -> ConfiguredServices:
    return ConfiguredServices(load(config_path))
