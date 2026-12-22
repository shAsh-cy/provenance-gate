"""Protocols at the seams of the gateway: labelling, policy, time and storage.

Responsibility: the interfaces that concrete labelers, policy engines, clocks
and stores implement, plus the small value types that cross them. Concrete
implementations are injected through constructors. This module must not
contain behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from mcp_relay.types import JsonObject, ToolCall, ToolDef, ToolResult
from mcp_relay.upstream import UpstreamIdentity

from provgate.config import ToolSpec
from provgate.errors import ErrorCode
from provgate.labelmap import LabelMap
from provgate.labels import Label


class Clock(Protocol):
    def now(self) -> float:
        """Wall-clock seconds since the Unix epoch (for records and expiry)."""
        ...

    def monotonic(self) -> float:
        """Monotonic seconds (for rate limits and TTLs)."""
        ...


class Store(Protocol):
    """A small key-value store for gateway state (pins, tokens, ledger)."""

    def get(self, key: str) -> bytes | None: ...

    def put(self, key: str, value: bytes) -> None: ...

    def create(self, key: str, value: bytes) -> bool:
        """Store ``value`` unless ``key`` has one. Of several callers one gets True."""
        ...

    def delete(self, key: str) -> None: ...

    def keys(self, prefix: str) -> list[str]: ...


class Labeler(Protocol):
    """Computes the label map of a tool result from the call and the result."""

    def label(self, call: ToolCall, result: ToolResult, spec: ToolSpec) -> LabelMap: ...


@dataclass(frozen=True, slots=True)
class ArgLabel:
    """The label of one argument, keyed by its JSONPath within the arguments."""

    path: str
    label: Label


@dataclass(frozen=True, slots=True)
class PolicyRequest:
    """Everything a decision depends on. Its canonical tuple is the cache key."""

    server_id: str
    tool: str
    spec: ToolSpec
    arg_labels: tuple[ArgLabel, ...]
    control_label: Label
    """``pc`` in mode A, the context label in mode B."""
    recipients: tuple[str, ...]
    principal: str
    endorsed_recipients: tuple[str, ...] = ()
    """Recipients the user named in this call (mode A, ADR 0063): P-F treats them
    as readers of the call's public and user inputs. Empty in mode B."""


@dataclass(frozen=True, slots=True)
class FlowStep:
    """One step of the explanation of a denial: which input, which label, why."""

    source: str
    label: Label
    reason: str


@dataclass(frozen=True, slots=True)
class Decision:
    allowed: bool
    rule: str
    """Id of the kernel rule (``kernel:P-T``, ``kernel:P-F``) or Cedar policy that decided."""
    code: ErrorCode | None = None
    path: tuple[FlowStep, ...] = ()
    """Flow path shown in approval prompts and the flow inspector."""
    content_args: tuple[str, ...] = ()
    """Content arguments of untrusted origin the call carries (ADR 0076). The gateway
    sets it on the decision an approval request shows; a policy engine leaves it empty."""
    content_labels: tuple[ArgLabel, ...] = ()
    """The label of every content argument of the call, set as ``content_args`` is, so an
    approval can show the integrity and confidentiality of what the call carries."""
    authority_labels: tuple[ArgLabel, ...] = ()
    """The label of every other named argument, set by the gateway in the same way: where
    each recipient, amount or id came from. Empty in mode B, as ``content_labels`` is."""
    decision_id: str = ""
    """Id of the decision record an approval request came from, set by the gateway."""


class PolicyEngine(Protocol):
    def decide(self, request: PolicyRequest) -> Decision: ...

    def decide_approved(self, request: PolicyRequest) -> Decision:
        """Decide a call whose exact approval was just consumed.

        The approval stands in for P-T and P-F only. Operator rules still run
        (with ``approved`` true), so a forbid without ``@approval`` still
        denies. Never cached.
        """
        ...


# ---- approvals ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    approval_id: str
    call_hash: str
    """SHA-256 of canonical (server id, tool, arguments, arg labels, control label,
    forwarded ``_meta``, context id); see ADR 0045."""
    context_id: str
    server_id: str
    tool: str
    arguments: JsonObject
    decision: Decision
    created_at: float
    expires_at: float
    status: Literal["pending", "approved", "denied", "expired", "used"]
    batched: int = 0
    """Further requests collapsed into this one by the per-context rate limit."""
    auto_denied: bool = False
    """True only on a request that ``ApprovalBroker.request`` refused at once
    (``approvals.auto_deny``). It can never be approved."""


class ApprovalBroker(Protocol):
    def request(self, call_hash: str, call: ToolCall, decision: Decision) -> ApprovalRequest:
        """A request for this call: a live one (pending or approved) for the same call
        hash and context if held, else a new pending one, a batch summary when rate
        limited, or one marked ``auto_denied``."""
        ...

    def approve(self, approval_id: str) -> ApprovalRequest: ...

    def deny(self, approval_id: str) -> ApprovalRequest: ...

    def consume(self, approval_id: str, call_hash: str, context_id: str) -> bool:
        """True exactly once for an approved, unexpired approval of this exact call."""
        ...

    def pending(self) -> list[ApprovalRequest]: ...

    def take_expired(self) -> list[ApprovalRequest]:
        """The requests that ran out, pending or approved and not used, or that were
        dropped to make room. Each is returned once."""
        ...

    def seconds_to_expiry(self) -> float | None:
        """Until the next held request runs out, 0 when one is due, None without one."""
        ...


# ---- pins ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolChange:
    tool: str
    change: Literal["added", "removed", "changed"]
    fields: tuple[str, ...]
    """Which of name, description, inputSchema, outputSchema, annotations differ."""


@dataclass(frozen=True, slots=True)
class PinStatus:
    server_id: str
    state: Literal["unpinned", "match", "changed"]
    identity_changed: bool
    changes: tuple[ToolChange, ...]
    manifest_sha256: str | None = None
    """SHA-256 of the observed manifest; ``approve`` must be given this value."""

    def blocked(self, tool: str) -> bool:
        """A tool is callable only when pinned and unchanged."""
        if self.state == "unpinned" or self.identity_changed:
            return True
        return any(c.tool == tool for c in self.changes)


class PinStore(Protocol):
    def observe(
        self, server_id: str, identity: UpstreamIdentity, tools: list[ToolDef]
    ) -> PinStatus: ...

    def compare(
        self, server_id: str, identity: UpstreamIdentity, tools: list[ToolDef]
    ) -> PinStatus:
        """The status ``observe`` would return, without recording ``tools`` as the
        observation: nothing is written."""
        ...

    def approve(self, server_id: str, sha256: str) -> None:
        """Approve the observed manifest of ``server_id`` only if its SHA-256 is
        ``sha256`` (from :attr:`PinStatus.manifest_sha256`), so a manifest that
        changed after the operator reviewed it is never approved."""
        ...

    def approved_tools(self, server_id: str) -> list[ToolDef]:
        """Definitions from the approved pin (what a mode A planner may see)."""
        ...


# ---- audit --------------------------------------------------------------------


class AuditSink(Protocol):
    def append(self, kind: str, body: JsonObject) -> None:
        """Queue the record in order; it is hashed into the chain off the caller's
        thread (ADR 0062). ``body`` must not be changed after the call."""
        ...
