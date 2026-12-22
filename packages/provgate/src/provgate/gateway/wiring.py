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
import re
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from functools import partial
from http.client import HTTPException
from pathlib import Path
from typing import cast

import uvicorn
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.sandbox.spec import RLimitSpec, SandboxSpec
from mcp_relay.server import RelayServer
from mcp_relay.transports import HttpUpstream, StdioUpstream, end_processes
from mcp_relay.types import JsonObject, JsonValue, ToolCall, ToolDef
from mcp_relay.upstream import Upstream, UpstreamIdentity
from starlette.applications import Starlette
from starlette.requests import Request

from provgate.approvals.broker import ApprovalBrokerImpl, canonical_call_hash
from provgate.audit.anchor import Head, anchor_key
from provgate.audit.record import AuditRecord
from provgate.audit.writer import AuditLog, read_tail, verify_dir
from provgate.cli.failures import explain
from provgate.cli.services import (
    OPERATOR_TOKEN_ENV,
    AnswerTooLargeError,
    AuditVerifyResult,
    GatewayTimeoutError,
    GatewayUnreachableError,
    NotAGatewayError,
    RequestRefusedError,
    ServicesUnavailableError,
    TokenMissingError,
    TokenUnusableError,
    netloc,
)
from provgate.clock import SystemClock
from provgate.config import GatewayConfig, HttpTransport, ServerConfig, StdioTransport
from provgate.gateway.app import STDIO_PREFIX, Gateway
from provgate.gateway.events import EventBus
from provgate.gateway.labeljson import parse_label
from provgate.gateway.labelling import LabellingStage
from provgate.gateway.ledger import FileLedger, mark_untracked
from provgate.gateway.seams import RandomIds
from provgate.gateway.serving import CallCutoff, GatewayServer, StopSignals, listen
from provgate.gateway.tokens import TokenScope, TokenStore, load_or_create_key
from provgate.jsonpath import format_path
from provgate.labelers.registry import standard_labelers
from provgate.labels import Label
from provgate.pins.store import PinError, PinStoreImpl
from provgate.policy.cedar import check_policy_dir, load_policies
from provgate.policy.engine import PolicyEngineImpl
from provgate.policy.roles import role_problem
from provgate.ports import ApprovalRequest, ArgLabel, Decision, FlowStep, PinStatus
from provgate.secrets.redactor import Redactor
from provgate.secrets.store import SecretStore, is_handle
from provgate.storage import FileStore, MemoryStore, OwnerLocks, file_lock

VERSION = "0.1.0"
SERVERS_SECONDS = 6.0
"""How long the servers may take to end after a signal on stdio: 2 s after the end of
their input, 2 s after SIGTERM, then SIGKILL."""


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
    def state_path(self) -> Path:
        """``state_dir`` without creating it, for commands that only read."""
        return self.path(self.config.state_dir)

    @property
    def state_dir(self) -> Path:
        directory = self.state_path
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


def _timeout(loaded: Loaded, transport: StdioTransport | HttpTransport) -> float:
    """The server's own timeout, else the one for all upstreams."""
    own = transport.timeout_seconds
    return loaded.config.http.upstream_timeout_seconds if own is None else own


def _stdio(loaded: Loaded, server: ServerConfig, transport: StdioTransport) -> Upstream:
    cwd = None if transport.cwd is None else str(loaded.path(transport.cwd))
    return StdioUpstream(
        server.id,
        transport.command,
        transport.args,
        cwd,
        sandbox=sandbox_spec(loaded, transport),
        timeout_seconds=_timeout(loaded, transport),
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
        _timeout(loaded, transport),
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
    cutoff: CallCutoff = field(default_factory=CallCutoff)

    def close(self) -> None:
        self.gateway.close()
        self.audit.close()


def _audit_key(loaded: Loaded) -> bytes:
    return anchor_key(load_or_create_key(loaded.state_dir / "server.key"))


def _tokens(loaded: Loaded, clock: SystemClock) -> TokenStore:
    state = loaded.state_dir
    return TokenStore(FileStore(state / "clients"), load_or_create_key(state / "server.key"), clock)


def startup_problem(loaded: Loaded) -> str | None:
    """Why the gateway would refuse to start with this config, or None. ``provgate
    doctor`` can report it before the gateway is started. Writes nothing."""
    problem = check_policy_dir(loaded.path(loaded.config.policy.cedar_dir))
    if problem is not None:
        return problem
    return PinAdminImpl(loaded.state_path, loaded.config.servers).role_problem()


def _require_startable(loaded: Loaded) -> None:
    """Raise what :func:`startup_problem` describes, before anything is opened."""
    load_policies(loaded.path(loaded.config.policy.cedar_dir))
    problem = PinAdminImpl(loaded.state_path, loaded.config.servers).role_problem()
    if problem is not None:
        raise PinError(problem)


def _ledger(loaded: Loaded, clock: SystemClock) -> FileLedger | None:
    """Mode B labels over restarts (ADR 0079). Build it before the audit log, whose
    files show that this state directory was in use before."""
    state = loaded.state_dir
    directory, lock = state / "contexts", partial(file_lock, state / "contexts.lock")
    if loaded.config.mode != "B":
        if directory.exists():
            mark_untracked(FileStore(directory), lock)
        return None

    def known() -> list[str]:
        clients = [client.context_id for client in _tokens(loaded, clock).clients()]
        return [*clients, f"{STDIO_PREFIX}recovered-{RandomIds().new_id()}"]

    used_before = any((state / "audit").glob("*"))
    sessions = OwnerLocks(state / "sessions")
    return FileLedger(
        FileStore(directory), known, used_before=used_before, lock=lock, sessions=sessions
    )


def build_stack(loaded: Loaded) -> Stack:
    _require_startable(loaded)
    config, clock = loaded.config, SystemClock()
    secrets = loaded.secrets()
    upstreams = [build_upstream(loaded, s) for s in config.servers]
    pins = PinStoreImpl(FileStore(loaded.state_dir / "pins"))

    def expected(server_id: str) -> list[ToolDef]:
        """The tools of a server not listed since the start, as it was last seen."""
        return gateway.pin_gate.visible(server_id, pins.status(server_id))

    registry = UpstreamRegistry(upstreams, monotonic=clock.monotonic, expected=expected)
    ledger = _ledger(loaded, clock)
    audit = AuditLog(loaded.state_dir / "audit", config.audit, clock, anchor_key=_audit_key(loaded))
    gateway = Gateway(
        config,
        policy=PolicyEngineImpl.from_config(config, loaded.root),
        approvals=ApprovalBrokerImpl(clock, config.approvals),
        pins=pins,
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
        ledger=ledger,
    )
    cutoff, stages = CallCutoff(), gateway.interceptors()
    labelling = next(i for i, stage in enumerate(stages) if isinstance(stage, LabellingStage))
    stages.insert(labelling, cutoff)
    relay = RelayServer(registry, stages, GatewayContexts(gateway), version=VERSION)
    return Stack(loaded, gateway, relay, audit, cutoff)


def _print_failure(exc: Exception) -> None:
    """For a process that ends before the command line could say why."""
    print(explain(exc, lambda *words: " ".join(["provgate", *words])).line(), file=sys.stderr)


@contextmanager
def _running(loaded: Loaded) -> Iterator[tuple[Stack, StopSignals]]:
    """A stack that is closed, with its audit log, before a signal ends the process.
    A server that this host cannot start stops the gateway here; one that does not
    answer is left out while the others are served."""
    _require_startable(loaded)
    for server in loaded.config.servers:
        upstream = build_upstream(loaded, server)
        if isinstance(upstream, StdioUpstream):
            upstream.check_host()
    stack = build_stack(loaded)

    def end() -> None:
        """What must happen before the process ends, however it does."""
        try:
            stack.audit.close()
        finally:
            end_processes()

    with StopSignals(end, _print_failure) as stop:
        try:
            yield stack, stop
        finally:
            try:
                stack.close()
            finally:
                end_processes()


def _on_port(loaded: Loaded, host: str, port: int) -> Loaded:
    http = loaded.config.http.model_copy(update={"host": host, "port": port})
    return Loaded(loaded.config.model_copy(update={"http": http}), loaded.root)


def _operator_app(gateway: Gateway) -> Starlette:
    return Starlette(routes=gateway.routes(), middleware=gateway.middleware())


async def _operator_server(gateway: Gateway, stop: StopSignals, host: str, port: int) -> None:
    config = partial(uvicorn.Config, host=host, port=port, log_level="warning", lifespan="off")
    server = GatewayServer(gateway, _operator_app(gateway), config, stop)
    try:
        await server.serve()
    except (OSError, SystemExit):
        print(f"provgate: operator API not available on {host}:{port}", file=sys.stderr)


async def _serve_stdio(stack: Stack, stop: StopSignals) -> None:
    """Serve until the client leaves. The thread that reads stdin cannot be
    cancelled, so a signal ends the process here, once the operator server has
    closed its streams and the servers have ended; ``end_process`` closes the audit
    log."""
    http = stack.loaded.config.http
    operator = asyncio.create_task(_operator_server(stack.gateway, stop, http.host, http.port))
    client = asyncio.create_task(stack.gateway.serve_stdio(stack.relay))
    stopped = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait({client, stopped}, return_when=asyncio.FIRST_COMPLETED)
        if stopped.done():
            await asyncio.wait({operator})
            stack.cutoff.cut()
            ending = asyncio.create_task(stack.relay.close_upstreams())
            await asyncio.wait({ending}, timeout=SERVERS_SECONDS)
            end_processes()
            stop.end_process()
        await client
    finally:
        for task in (stopped, operator):
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


# ---- services for the CLI -------------------------------------------------------------


class PinAdminImpl:
    """The pins on disk now. Without a pins directory there are none, and reading
    does not create it, so ``doctor`` and ``pin list`` write nothing."""

    __slots__ = ("_servers", "_state")

    def __init__(self, state: Path, servers: Sequence[ServerConfig] = ()) -> None:
        self._state = state
        self._servers = {s.id: s for s in servers}

    @property
    def _pins(self) -> PinStoreImpl:
        directory = self._state / "pins"
        try:
            self._state.lstat()
            self._state.mkdir(exist_ok=True)  # an error when it is not a directory
            directory.lstat()
        except FileNotFoundError:
            return PinStoreImpl(MemoryStore())
        return PinStoreImpl(FileStore(directory))

    def role_problem(self) -> str | None:
        """What is wrong with an argument role of an approved tool, or None (ADR 0076)."""
        pins = self._pins
        found = (role_problem(s, pins.approved_tools(s.id)) for s in self._servers.values())
        return next((problem for problem in found if problem is not None), None)

    def statuses(self) -> list[PinStatus]:
        return self._pins.servers()

    def unseen(self) -> list[str]:
        pins = self._pins
        return sorted(s for s in self._servers if pins.status(s).manifest_sha256 is None)

    def approve(self, server_id: str, sha256: str) -> None:
        """Refuses a manifest the config's argument roles do not fit (ADR 0076)."""
        server = self._servers.get(server_id)
        problem = role_problem(server, self._pins.observed_tools(server_id)) if server else None
        if problem is not None:
            raise PinError(problem)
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A gateway never redirects, and following one would send the token elsewhere."""

    def redirect_request(self, *_: object) -> None:
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
"""Straight to loopback: no proxy from the environment, no redirects."""
_TOKEN = re.compile(r"[!-~]+")
_ERROR_CODE = re.compile(r"\w{1,64}", re.ASCII)
ANSWER_SECONDS = 10.0
"""For the whole answer, however slowly its bytes arrive."""
MAX_ANSWER_BYTES = 64 * 1024 * 1024


def _in_time(work: Callable[[], bytes], seconds: float) -> bytes:
    """``work()`` on its own thread, since a socket timeout only bounds one read.
    Raises TimeoutError after ``seconds``; the thread then ends with the process."""
    done: Future[bytes] = Future()

    def run() -> None:
        try:
            done.set_result(work())
        except Exception as exc:
            done.set_exception(exc)

    threading.Thread(target=run, name="provgate-operator", daemon=True).start()
    return done.result(seconds)


class OperatorClient:
    """Approvals and context resets on a running gateway, over its operator routes.

    An answer that is not in the shape those routes send is a NotAGatewayError."""

    __slots__ = ("_address", "_token")

    def __init__(self, host: str, port: int, token: str | None) -> None:
        self._address = netloc(host, port)
        self._token = token

    @property
    def address(self) -> str:
        return self._address

    def _send(self, method: str, path: str) -> JsonObject:
        if not self._token:
            raise TokenMissingError(self._address)
        if not _TOKEN.fullmatch(self._token):
            raise TokenUnusableError(self._address)
        request = urllib.request.Request(
            f"http://{self._address}{path}",
            method=method,
            headers={"Authorization": f"Bearer {self._token}"},
        )

        def exchange() -> bytes:
            try:
                with _OPENER.open(request, timeout=ANSWER_SECONDS) as response:
                    return cast(bytes, response.read(MAX_ANSWER_BYTES + 1))
            except urllib.error.HTTPError as exc:
                raise self._refused(exc) from exc

        try:
            answer = _in_time(exchange, ANSWER_SECONDS)
            if len(answer) > MAX_ANSWER_BYTES:
                raise AnswerTooLargeError(self._address)
            body = json.loads(answer)
        except TimeoutError as exc:
            raise GatewayTimeoutError(self._address) from exc
        except (urllib.error.URLError, OverflowError) as exc:
            if isinstance(getattr(exc, "reason", None), TimeoutError):
                raise GatewayTimeoutError(self._address) from exc
            raise GatewayUnreachableError(self._address) from exc
        except (OSError, HTTPException, ValueError, RecursionError) as exc:
            raise NotAGatewayError(self._address) from exc
        if not isinstance(body, dict):
            raise NotAGatewayError(self._address)
        return body

    def _refused(self, response: urllib.error.HTTPError) -> ServicesUnavailableError:
        try:
            body = json.loads(response.read(4096))
        except (OSError, HTTPException, ValueError, RecursionError):
            return NotAGatewayError(self._address)
        code = body.get("error") if isinstance(body, dict) else None
        if not isinstance(code, str) or not _ERROR_CODE.fullmatch(code):
            return NotAGatewayError(self._address)
        return RequestRefusedError(self._address, response.code, code)

    def _resolve(self, approval_id: str, verb: str, status: str) -> ApprovalRequest:
        item = self._send("POST", f"/approvals/{approval_id}/{verb}")
        if (item.get("approval_id"), item.get("status")) != (approval_id, status):
            raise NotAGatewayError(self._address)
        return self._checked(item)

    def _checked(self, item: JsonValue) -> ApprovalRequest:
        if not isinstance(item, dict) or not _is_approval(item):
            raise NotAGatewayError(self._address)
        approval = _approval(item)
        if len(approval.decision.path) != len(_steps(item)):
            raise NotAGatewayError(self._address)
        return approval

    def pending(self) -> list[ApprovalRequest]:
        items = self._send("GET", "/approvals").get("approvals")
        if not isinstance(items, list):
            raise NotAGatewayError(self._address)
        found = [self._checked(item) for item in items]
        return [approval for approval in found if approval.status == "pending"]

    def approve(self, approval_id: str) -> ApprovalRequest:
        return self._resolve(approval_id, "approve", "approved")

    def deny(self, approval_id: str) -> ApprovalRequest:
        return self._resolve(approval_id, "deny", "denied")

    def reset(self, context_id: str) -> bool:
        body = self._send("POST", f"/contexts/{context_id}/reset")
        existed = body.get("existed")
        if body.get("context_id") != context_id or not isinstance(existed, bool):
            raise NotAGatewayError(self._address)
        return existed


_STATUSES: frozenset[str] = frozenset({"pending", "approved", "denied", "expired", "used"})


def _is_approval(item: JsonObject) -> bool:
    """Whether ``item`` has every field ``operator_api.approval_json`` sends."""
    texts = ("approval_id", "call_hash", "context_id", "server", "tool", "rule")
    numbers = ("created_at", "expires_at", "batched")
    return (
        all(isinstance(item.get(k), str) and item[k] for k in texts)
        and all(type(item.get(k)) in (int, float) for k in numbers)
        and isinstance(item.get("arguments"), dict)
        and isinstance(item.get("path"), list)
        and item.get("status") in tuple(_STATUSES)
    )


def _steps(item: JsonObject) -> list[JsonValue]:
    path = item.get("path")
    return path if isinstance(path, list) else []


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


def _names(value: JsonValue) -> tuple[str, ...]:
    return tuple(v for v in value if isinstance(v, str)) if isinstance(value, list) else ()


def _labels(value: JsonValue) -> tuple[ArgLabel, ...]:
    """The labels of an approval's arguments; malformed entries are skipped."""
    found: list[ArgLabel] = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            label = parse_label(item.get("label"))
        except ValueError:
            continue
        found.append(ArgLabel(format_path((_text(item, "arg"),)), label))
    return tuple(found)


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
        decision=Decision(
            allowed=False,
            rule=_text(item, "rule"),
            path=_path(item.get("path")),
            content_args=_names(item.get("content_args")),
            content_labels=_labels(item.get("content_labels")),
            authority_labels=_labels(item.get("authority_labels")),
            decision_id=_text(item, "decision_id"),
        ),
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

    def scope(self, client_id: str) -> TokenScope | None:
        found = (c.scope for c in self._tokens.clients() if c.client_id == client_id)
        return next(found, None)


class ConfiguredServices:
    """``Services`` for one config file. Builds the running stack only to serve."""

    def __init__(self, loaded: Loaded) -> None:
        self._loaded = loaded
        self.use_gateway(loaded.config.http.host, loaded.config.http.port)

    def use_gateway(self, host: str, port: int) -> None:
        self._operator = OperatorClient(host, port, os.environ.get(OPERATOR_TOKEN_ENV))

    @property
    def state_path(self) -> Path:
        return self._loaded.state_path

    @property
    def pins(self) -> PinAdminImpl:
        return PinAdminImpl(self._loaded.state_path, self._loaded.config.servers)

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
        with _running(self._loaded) as (stack, stop):
            asyncio.run(_serve_stdio(stack, stop))
        return 0

    def serve_http(self, host: str, port: int) -> int:
        loaded = _on_port(self._loaded, host, port)
        with listen(host, port) as sock, _running(loaded) as (stack, stop):
            app = stack.gateway.http_app(stack.relay)
            config = partial(uvicorn.Config, host=host, port=port)
            server = GatewayServer(stack.gateway, app, config, stop, stack.cutoff)
            server.run(sockets=[sock])
        return 0


def build_services(config_path: Path) -> ConfiguredServices:
    return ConfiguredServices(load(config_path))
