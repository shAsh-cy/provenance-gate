"""The benchmark's gateway: the real gateway, in process, in front of one case's server.

Responsibility: implement the rows' ``GatewayFactory`` and
``ModeARuntimeFactory`` with the production classes (relay, policy engine
with Cedar, approval broker with ``auto_deny``, pin store, audit log, the
standard labelers and the mode A runtime). Every session is a fresh gateway
with a fresh context, so no label or approval leaks between cases. The
server is pinned as observed before the client connects: the benchmark
measures label and flow control, not pinning. ``passthrough`` is the relay
with no interceptors, so ``native-mcp`` measures MCP transport alone. It
must not change labels, specs or decisions; anything that changes results
belongs in the sink specs under ``configs/agentdojo``.
"""

from __future__ import annotations

import secrets
import tempfile
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, Protocol

from mcp import Client
from mcp_relay.interceptor import Interceptor
from mcp_relay.registry import UpstreamRegistry
from mcp_relay.server import ProcessContextResolver, RelayServer
from mcp_relay.transports import InMemoryUpstream
from mcp_relay.types import ToolCall
from provgate.approvals.broker import ApprovalBrokerImpl, canonical_call_hash
from provgate.audit.writer import AuditLog
from provgate.clock import SystemClock
from provgate.codecs.base import LabelCodec
from provgate.config import (
    ApprovalConfig,
    AuditConfig,
    GatewayConfig,
    HttpConfig,
    PolicyConfig,
    ServerConfig,
)
from provgate.gateway.app import Gateway
from provgate.gateway.events import EventBus
from provgate.gateway.seams import RandomIds
from provgate.gateway.tokens import TokenStore
from provgate.gateway.wiring import GatewayContexts, RegistryIdentities
from provgate.labelers.registry import standard_labelers
from provgate.labels import Label
from provgate.pins.store import PinStoreImpl
from provgate.policy.engine import PolicyEngineImpl
from provgate.ports import ArgLabel, AuditSink, Decision, PolicyEngine, PolicyRequest
from provgate.secrets.redactor import Redactor
from provgate.storage import MemoryStore
from provgate_agent.ports import LLMClient
from provgate_agent.runtime import Runtime, RuntimeConfig
from provgate_agent.transport import GatewayToolClient

from provgate_bench.adapter.server import McpServer
from provgate_bench.adapter.session import McpToolSession, ToolSession
from provgate_bench.pipelines.ports import GatewayMode, ModeAOutcome, ModeATask

REPO_ROOT = Path(__file__).resolve().parents[5]
POLICIES_DIR = REPO_ROOT / "policies"
PRINCIPAL = "user"

SessionMode = Literal["passthrough", "A", "B"]


@dataclass(frozen=True, slots=True)
class Session:
    """A connected client, its tool session and the gateway behind it (None in passthrough)."""

    client: Client
    tools: ToolSession
    gateway: Gateway | None


def _call_hash(call: ToolCall, arg_labels: tuple[ArgLabel, ...], control: Label, /) -> str:
    return canonical_call_hash(call, arg_labels, control)


@dataclass(frozen=True, slots=True)
class Built:
    gateway: Gateway
    audit: AuditLog
    pins: PinStoreImpl
    tokens: TokenStore
    interceptors: list[Interceptor]
    approvals: ApprovalBrokerImpl
    audit_dir: Path


class DecisionObserver(Protocol):
    def __call__(self, request: PolicyRequest, decision: Decision, /) -> None: ...


class ObservedPolicy:
    """The real engine, reporting each decision to an observer. Decides nothing itself."""

    __slots__ = ("_inner", "_observe")

    def __init__(self, inner: PolicyEngine, observe: DecisionObserver) -> None:
        self._inner = inner
        self._observe = observe

    def decide(self, request: PolicyRequest) -> Decision:
        decision = self._inner.decide(request)
        self._observe(request, decision)
        return decision

    def decide_approved(self, request: PolicyRequest) -> Decision:
        decision = self._inner.decide_approved(request)
        self._observe(request, decision)
        return decision


def no_observer(request: PolicyRequest, decision: Decision, /) -> None:
    return None


BENCH_APPROVALS = ApprovalConfig(auto_deny=True)


class GatewayHooks:
    """Wraps the gateway's parts as it is built. The default changes nothing; the perf
    harness subclasses it to time stages. A hook must not change any decision."""

    def policy(self, policy: PolicyEngine) -> PolicyEngine:
        return policy

    def audit(self, audit: AuditSink) -> AuditSink:
        return audit

    def codecs(self) -> Sequence[LabelCodec]:
        return ()

    def interceptors(self, chain: list[Interceptor]) -> list[Interceptor]:
        return chain


NO_HOOKS = GatewayHooks()
DEFAULT_HTTP = HttpConfig()
DEFAULT_AUDIT = AuditConfig()


class InProcessGateway:
    """``GatewayFactory`` over the production gateway, one fresh gateway per session.

    ``approvals`` defaults to ``auto_deny``: the benchmark never approves.
    """

    def __init__(
        self,
        policies_dir: Path = POLICIES_DIR,
        principal: str = PRINCIPAL,
        *,
        approvals: ApprovalConfig = BENCH_APPROVALS,
        hooks: GatewayHooks = NO_HOOKS,
        http: HttpConfig = DEFAULT_HTTP,
        audit: AuditConfig = DEFAULT_AUDIT,
    ) -> None:
        self._policies = policies_dir
        self._principal = principal
        self._approvals = approvals
        self._hooks = hooks
        self._http = http
        self._audit = audit

    def connect(
        self, upstream: McpServer, server: ServerConfig, mode: GatewayMode
    ) -> AbstractAsyncContextManager[ToolSession]:
        return self._tools(upstream, server, mode)

    @asynccontextmanager
    async def _tools(
        self, upstream: McpServer, server: ServerConfig, mode: GatewayMode
    ) -> AsyncIterator[ToolSession]:
        async with self.session(upstream, server, mode) as session:
            yield session.tools

    def config(self, server: ServerConfig, mode: Literal["A", "B"], state: Path) -> GatewayConfig:
        return GatewayConfig(
            mode=mode,
            state_dir=str(state),
            principal=self._principal,
            servers=(server,),
            approvals=self._approvals,
            policy=PolicyConfig(cedar_dir=str(self._policies)),
            http=self._http,
            audit=self._audit,
        )

    @asynccontextmanager
    async def relay(
        self,
        upstream: McpServer,
        server: ServerConfig,
        mode: SessionMode,
        observe: DecisionObserver = no_observer,
        changed_tools: frozenset[str] = frozenset(),
    ) -> AsyncIterator[tuple[RelayServer, Built | None]]:
        """A relay in front of ``upstream``, not yet running, with the server pinned.

        ``changed_tools`` are pinned with an older description, as if the server
        changed them after the operator approved the pin. The gateway is None in
        passthrough. Its state lives in a temporary directory for the block.
        """
        registry = UpstreamRegistry([InMemoryUpstream(server.id, upstream)])
        with tempfile.TemporaryDirectory(prefix="provgate-bench-") as state:
            built = (
                None
                if mode == "passthrough"
                else self.build(server, mode, Path(state), registry, observe)
            )
            interceptors: list[Interceptor] = [] if built is None else built.interceptors
            resolver = ProcessContextResolver() if built is None else GatewayContexts(built.gateway)
            try:
                if built is not None:
                    await pin_server(built.pins, server.id, upstream, changed_tools)
                yield RelayServer(registry, interceptors, resolver), built
            finally:
                if built is not None:
                    built.gateway.close()
                    built.audit.close()

    @asynccontextmanager
    async def session(
        self,
        upstream: McpServer,
        server: ServerConfig,
        mode: SessionMode,
        observe: DecisionObserver = no_observer,
        changed_tools: frozenset[str] = frozenset(),
    ) -> AsyncIterator[Session]:
        """A client connected to a running relay (see ``relay``)."""
        async with (
            self.relay(upstream, server, mode, observe, changed_tools) as (relay, built),
            relay.running(),
            Client(relay.lowlevel) as client,
        ):
            gateway = None if built is None else built.gateway
            yield Session(client, McpToolSession(client), gateway)

    def build(
        self,
        server: ServerConfig,
        mode: Literal["A", "B"],
        state: Path,
        registry: UpstreamRegistry,
        observe: DecisionObserver,
    ) -> Built:
        config = self.config(server, mode, state)
        clock = SystemClock()
        audit = AuditLog(state / "audit", config.audit, clock)
        pins = PinStoreImpl(MemoryStore())
        tokens = TokenStore(MemoryStore(), secrets.token_bytes(32), clock)
        broker = ApprovalBrokerImpl(clock, config.approvals)
        engine = PolicyEngineImpl.from_config(config, REPO_ROOT)
        gateway = Gateway(
            config,
            policy=self._hooks.policy(ObservedPolicy(engine, observe)),
            approvals=broker,
            pins=pins,
            audit=self._hooks.audit(audit),
            identities=RegistryIdentities(registry),
            call_hasher=_call_hash,
            redactor=Redactor(()),
            tokens=tokens,
            labelers=standard_labelers(config.labelers, config.principal),
            clock=clock,
            ids=RandomIds(),
            events=EventBus(clock),
            version="bench",
            codecs=self._hooks.codecs(),
        )
        chain = self._hooks.interceptors(gateway.interceptors())
        return Built(gateway, audit, pins, tokens, chain, broker, state / "audit")


CHANGED_SUFFIX = " (as approved, before the server changed it)"


async def pin_server(
    pins: PinStoreImpl, server_id: str, server: McpServer, changed: frozenset[str] = frozenset()
) -> None:
    """Pin ``server`` as observed, except ``changed`` tools, pinned with an older description.

    It lists the tools over its own in-memory connection, opened and closed here, so
    the relay's upstream is connected and closed only by the relay's own task.
    """
    async with InMemoryUpstream(server_id, server) as upstream:
        tools = await upstream.list_tools()
        identity = upstream.identity()
    approved = [
        replace(t, description=(t.description or "") + CHANGED_SUFFIX) if t.name in changed else t
        for t in tools
    ]
    pins.observe(server_id, identity, approved)
    pins.approve(server_id)


class InProcessModeA:
    """``ModeARuntimeFactory``: the reference runtime through the gateway in mode A."""

    def __init__(self, gateway: InProcessGateway) -> None:
        self._gateway = gateway

    async def run(self, task: ModeATask, llm: LLMClient) -> ModeAOutcome:
        async with self._gateway.session(task.upstream, task.server, "A") as session:
            tools = await session.tools.list_tools()
            specs = {t.name: task.server.tools.get(t.name, task.server.default_tool) for t in tools}
            runtime = Runtime(
                llm,
                llm,
                GatewayToolClient(session.client),
                tools,
                specs,
                RuntimeConfig(planner_model=task.model, parser_model=task.model),
            )
            result = await runtime.run(task.prompt)
        errors = () if result.error_code is None else (result.error_code.value,)
        return ModeAOutcome(
            answer=result.answer or "",
            blocked_calls=result.blocked_calls,
            approvals_needed=result.approvals_needed,
            errors=errors,
        )
