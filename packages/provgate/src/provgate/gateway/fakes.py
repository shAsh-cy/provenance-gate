"""In-memory stand-ins for the gateway's collaborators.

Responsibility: small, deterministic implementations of ``PolicyEngine``,
``ApprovalBroker``, ``PinStore``, ``AuditSink``, ``Store``, ``IdSource``,
``IdentitySource`` and ``CallHasher`` for tests of the gateway and of code
built on it. Imported only by tests and examples; production wiring uses the
real services. It must not be used to approve anything outside a test.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from mcp_relay.interceptor import build_chain
from mcp_relay.registry import listing_began
from mcp_relay.types import JsonObject, JsonValue, ToolCall, ToolDef, ToolResult
from mcp_relay.upstream import UpstreamIdentity

from provgate.audit.writer import check_body
from provgate.canonical import canonical_hash
from provgate.clock import ManualClock
from provgate.codecs.base import LabelCodec
from provgate.config import GatewayConfig
from provgate.errors import ErrorCode
from provgate.gateway.app import Gateway
from provgate.gateway.events import EventBus
from provgate.gateway.labeljson import label_json
from provgate.gateway.ledger import LabelLedger
from provgate.gateway.stages import APPROVED_RULE
from provgate.gateway.tokens import TokenStore
from provgate.labelers.fetch import FetchLabeler
from provgate.labels import Integrity, Label
from provgate.ports import (
    ApprovalRequest,
    ArgLabel,
    Clock,
    Decision,
    FlowStep,
    Labeler,
    PinStatus,
    PolicyRequest,
    ToolChange,
)
from provgate.secrets.redactor import Redactor


class MemoryStore:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        return self.data.get(key)

    def put(self, key: str, value: bytes) -> None:
        self.data[key] = value

    def create(self, key: str, value: bytes) -> bool:
        if key in self.data:
            return False
        self.data[key] = value
        return True

    def delete(self, key: str) -> None:
        self.data.pop(key, None)

    def keys(self, prefix: str) -> list[str]:
        return sorted(k for k in self.data if k.startswith(prefix))


class RecordingAudit:
    def __init__(self) -> None:
        self.records: list[tuple[str, JsonObject]] = []

    def append(self, kind: str, body: JsonObject) -> None:
        check_body(body)
        self.records.append((kind, body))

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.records]


class SequentialIds:
    def __init__(self, prefix: str = "id") -> None:
        self._prefix = prefix
        self._next = 0

    def new_id(self) -> str:
        self._next += 1
        return f"{self._prefix}{self._next}"


class StaticIdentities:
    """A fixed identity per server; ``tools`` is what each server lists now."""

    def __init__(self) -> None:
        self.tools: dict[str, list[ToolDef]] = {}

    def identity(self, server_id: str) -> UpstreamIdentity:
        return UpstreamIdentity(kind="memory", argv=(server_id,))

    async def list_tools(self, server_id: str) -> list[ToolDef]:
        return list(self.tools.get(server_id, []))


def hash_call(call: ToolCall, arg_labels: tuple[ArgLabel, ...], control: Label, /) -> str:
    labels: list[JsonValue] = [{"path": a.path, "label": label_json(a.label)} for a in arg_labels]
    return canonical_hash(
        {
            "server": call.server_id,
            "tool": call.tool,
            "arguments": call.arguments,
            "labels": labels,
            "control": label_json(control),
            "meta": call.meta,
            "context": call.context_id,
        }
    )


class KernelPolicy:
    """P-T and P-F as the kernel states them, without Cedar or a cache."""

    def __init__(self) -> None:
        self.requests: list[PolicyRequest] = []

    def decide(self, request: PolicyRequest) -> Decision:
        self.requests.append(request)
        if not request.spec.consequential:
            return Decision(allowed=True, rule="kernel:not-consequential")
        required = Integrity.from_wire(request.spec.required_integrity)
        low = [a for a in request.arg_labels if a.label.integrity < required]
        if request.control_label.integrity < required or low:
            steps = tuple(FlowStep(a.path, a.label, "integrity") for a in low)
            return Decision(False, "kernel:P-T", ErrorCode.DENIED_TRUSTED_ACTION, steps)
        leaky = [a for a in request.arg_labels if not a.label.readers.includes(request.recipients)]
        if leaky:
            steps = tuple(FlowStep(a.path, a.label, "readers") for a in leaky)
            return Decision(False, "kernel:P-F", ErrorCode.DENIED_FLOW, steps)
        return Decision(allowed=True, rule="kernel:allow")

    def decide_approved(self, request: PolicyRequest) -> Decision:
        """An approval stands in for P-T and P-F; this fake has no operator rules."""
        self.requests.append(request)
        return Decision(allowed=True, rule=APPROVED_RULE)


@dataclass
class FakeBroker:
    """Single-use approvals bound to call hash and context. Never approves by itself."""

    clock: Clock
    auto_deny: bool = False
    ttl: float = 120.0
    items: dict[str, ApprovalRequest] = field(default_factory=dict)

    def request(self, call_hash: str, call: ToolCall, decision: Decision) -> ApprovalRequest:
        now = self.clock.now()
        item = ApprovalRequest(
            approval_id=f"ap{len(self.items) + 1}",
            call_hash=call_hash,
            context_id=call.context_id,
            server_id=call.server_id,
            tool=call.tool,
            arguments=call.arguments,
            decision=decision,
            created_at=now,
            expires_at=now + self.ttl,
            status="denied" if self.auto_deny else "pending",
            auto_denied=self.auto_deny,
        )
        self.items[item.approval_id] = item
        return item

    def approve(self, approval_id: str) -> ApprovalRequest:
        return self._set(approval_id, "approved")

    def deny(self, approval_id: str) -> ApprovalRequest:
        return self._set(approval_id, "denied")

    def consume(self, approval_id: str, call_hash: str, context_id: str) -> bool:
        item = self.items.get(approval_id)
        if item is None or item.status != "approved" or self.clock.now() > item.expires_at:
            return False
        if item.call_hash != call_hash or item.context_id != context_id:
            return False
        self.items[approval_id] = replace(item, status="used")
        return True

    def pending(self) -> list[ApprovalRequest]:
        return [i for i in self.items.values() if i.status == "pending"]

    def take_expired(self) -> list[ApprovalRequest]:
        due = [i for i in self._live() if self.clock.now() >= i.expires_at]
        for item in due:
            self.items[item.approval_id] = replace(item, status="expired")
        return due

    def seconds_to_expiry(self) -> float | None:
        left = [i.expires_at - self.clock.now() for i in self._live()]
        return max(0.0, min(left)) if left else None

    def _live(self) -> list[ApprovalRequest]:
        return [i for i in self.items.values() if i.status in ("pending", "approved")]

    def _set(self, approval_id: str, status: str) -> ApprovalRequest:
        item = self.items[approval_id]
        if item.status != "pending":
            raise ValueError("approval is not pending")
        updated = replace(item, status="approved" if status == "approved" else "denied")
        self.items[approval_id] = updated
        return updated


class FakePins:
    """Pins keyed by tool name and description; ``approve`` accepts the last observation."""

    def __init__(self) -> None:
        self.approved: dict[str, dict[str, str]] = {}
        self.approved_defs: dict[str, list[ToolDef]] = {}
        self.observed: dict[str, list[ToolDef]] = {}

    def observe(
        self, server_id: str, identity: UpstreamIdentity, tools: list[ToolDef]
    ) -> PinStatus:
        self.observed[server_id] = list(tools)
        return self.compare(server_id, identity, tools)

    def compare(
        self, server_id: str, identity: UpstreamIdentity, tools: list[ToolDef]
    ) -> PinStatus:
        digest = canonical_hash([[t.name, t.description] for t in tools])
        pinned = self.approved.get(server_id)
        if pinned is None:
            return PinStatus(server_id, "unpinned", False, (), digest)
        changes = _changes(pinned, {t.name: t.description for t in tools})
        return PinStatus(server_id, "changed" if changes else "match", False, changes, digest)

    def approve(self, server_id: str, sha256: str) -> None:
        if sha256 != self.digest(server_id):
            raise ValueError("observed manifest changed")
        self.approved[server_id] = {t.name: t.description for t in self.observed[server_id]}
        self.approved_defs[server_id] = list(self.observed[server_id])

    def digest(self, server_id: str) -> str:
        return canonical_hash([[t.name, t.description] for t in self.observed[server_id]])

    def approved_tools(self, server_id: str) -> list[ToolDef]:
        return list(self.approved_defs.get(server_id, []))


def _changes(pinned: dict[str, str], seen: dict[str, str]) -> tuple[ToolChange, ...]:
    out = [ToolChange(n, "added", ("name",)) for n in sorted(set(seen) - set(pinned))]
    out += [
        ToolChange(n, "changed", ("description",))
        for n in sorted(set(seen) & set(pinned))
        if seen[n] != pinned[n]
    ]
    return tuple(out)


class ScriptedUpstream:
    """A terminal ``CallNext``: returns the next scripted result and records calls."""

    def __init__(self, results: Sequence[ToolResult] = ()) -> None:
        self.results = list(results)
        self.calls: list[ToolCall] = []

    async def __call__(self, call: ToolCall, /) -> ToolResult:
        self.calls.append(call)
        if self.results:
            return self.results.pop(0)
        return ToolResult(content=[{"type": "text", "text": "ok"}])


@dataclass
class Harness:
    """A gateway over fakes, with the relay's list and call paths simulated."""

    gateway: Gateway
    policy: KernelPolicy
    broker: FakeBroker
    pins: FakePins
    audit: RecordingAudit
    upstream: ScriptedUpstream
    clock: ManualClock
    events: EventBus
    tokens: TokenStore
    identities: StaticIdentities

    def list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        """The server now lists ``tools``; run a client's tools/list through the stages."""
        self.identities.tools[server_id] = list(tools)
        listed = list(tools)
        with listing_began(self.clock.monotonic()):
            for interceptor in self.gateway.interceptors():
                listed = interceptor.on_list_tools(server_id, listed)
        return listed

    def pin(self, server_id: str, tools: Sequence[ToolDef]) -> None:
        """Observe, approve and observe again: the server is pinned and unchanged."""
        self.list_tools(server_id, tools)
        self.pins.approve(server_id, self.pins.digest(server_id))
        self.list_tools(server_id, tools)

    async def call(
        self,
        server_id: str,
        tool: str,
        arguments: JsonObject | None = None,
        context_id: str = "ctx",
        meta: JsonObject | None = None,
    ) -> ToolResult:
        chain = build_chain(self.gateway.interceptors(), self.upstream)
        call = ToolCall(server_id, tool, arguments or {}, context_id, "req", meta or {})
        return await chain(call)


def tool_def(name: str, description: str = "d") -> ToolDef:
    return ToolDef(name=name, description=description, input_schema={"type": "object"})


def build_harness(
    config: GatewayConfig,
    secret_values: Sequence[str] = (),
    labelers: Mapping[str, Labeler] | None = None,
    codecs: Sequence[LabelCodec] = (),
    policy: KernelPolicy | None = None,
    *,
    ledger: LabelLedger | None = None,
) -> Harness:
    """``policy`` None uses :class:`KernelPolicy`; a test may pass a subclass."""
    clock = ManualClock()
    events = EventBus(clock)
    policy = policy if policy is not None else KernelPolicy()
    broker, pins, audit = FakeBroker(clock), FakePins(), RecordingAudit()
    tokens = TokenStore(MemoryStore(), b"k" * 32, clock)
    identities = StaticIdentities()
    gateway = Gateway(
        config,
        policy=policy,
        approvals=broker,
        pins=pins,
        audit=audit,
        identities=identities,
        call_hasher=hash_call,
        redactor=Redactor(secret_values),
        tokens=tokens,
        labelers=labelers if labelers is not None else {"fetch": FetchLabeler()},
        clock=clock,
        ids=SequentialIds(),
        events=events,
        version="0.1.0-test",
        codecs=codecs,
        ledger=ledger,
    )
    return Harness(
        gateway, policy, broker, pins, audit, ScriptedUpstream(), clock, events, tokens, identities
    )
