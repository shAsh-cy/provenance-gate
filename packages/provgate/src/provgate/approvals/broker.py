"""The approval broker: human approvals bound to one exact call.

Responsibility: create approval requests for denied calls, record a human's
approve or deny, and let the gateway consume an approval exactly once for the
exact call it was granted for (SHA-256 of the canonical server id, tool,
arguments, argument labels, control label, forwarded request ``_meta`` and
context id). Approvals expire after
``ttl_seconds``. Each context may raise at most ``per_minute`` prompts in any
60-second window; further requests in that window are collapsed into one batch
summary request per context whose ``batched`` count grows instead of new
prompts. A batch summary never authorises a call. ``auto_deny`` (benchmark
only) denies every request immediately and counts it. A request that runs out
is handed out once by ``take_expired``. This module must not
decide policy, write the audit log or call upstream servers.
"""

from __future__ import annotations

import secrets
from collections import OrderedDict, deque
from collections.abc import Iterable
from dataclasses import dataclass, replace

from mcp_relay.types import ToolCall

from provgate.canonical import JsonValue, canonical_hash
from provgate.config import ApprovalConfig
from provgate.errors import ErrorCode
from provgate.labels import Label
from provgate.ports import ApprovalRequest, ArgLabel, Clock, Decision

WINDOW_SECONDS = 60.0
RULE_RATE_LIMIT = "approvals:rate-limit"
DEFAULT_MAX_PENDING = 1024
_LIVE = ("pending", "approved")


class UnknownApprovalError(KeyError):
    """No approval with this id is held (never existed, or evicted after expiry)."""


class ApprovalStateError(ValueError):
    """The approval is not pending, so it cannot be approved or denied."""

    def __init__(self, approval_id: str, status: str) -> None:
        super().__init__(f"approval {approval_id} is {status}")
        self.status = status


def _label_json(label: Label) -> list[JsonValue]:
    readers = label.readers.sorted()
    return [
        label.integrity.wire,
        label.confidentiality.wire,
        None if readers is None else list(readers),
    ]


def canonical_call_hash(call: ToolCall, arg_labels: Iterable[ArgLabel], control: Label) -> str:
    """SHA-256 of canonical (server id, tool, arguments, argument labels, control label,
    ``_meta``, context id).

    ``call.meta`` must be the ``_meta`` that is forwarded upstream (the gateway's
    own keys removed), so an approval covers exactly what the server receives.
    The control label is ``pc`` in mode A: the same arguments sent under a
    different branch are a different call.
    """
    labels: list[JsonValue] = sorted(
        ([a.path, *_label_json(a.label)] for a in arg_labels), key=canonical_hash
    )
    return canonical_hash(
        {
            "server_id": call.server_id,
            "tool": call.tool,
            "arguments": call.arguments,
            "arg_labels": labels,
            "control_label": _label_json(control),
            "meta": call.meta,
            "context_id": call.context_id,
        }
    )


@dataclass(slots=True)
class _Entry:
    request: ApprovalRequest
    deadline: float
    """Monotonic time at which the approval expires."""
    is_batch: bool


@dataclass(frozen=True, slots=True)
class BrokerStats:
    prompts: int
    batched: int
    auto_denied: int
    held: int


class ApprovalBrokerImpl:
    """Single-use, call-bound, expiring approvals with per-context rate limits.

    Bounds: at most ``max_pending`` held requests (oldest evicted, which makes
    it unusable, so an open one counts as expired); a request is dropped
    ``ttl_seconds`` after it expires. Rate windows: one per context that
    prompted in the last 60 s, at most ``max_pending`` of them (least recently
    used evicted).
    """

    def __init__(
        self, clock: Clock, config: ApprovalConfig, max_pending: int = DEFAULT_MAX_PENDING
    ) -> None:
        self._clock = clock
        self._config = config
        self._max = max(1, max_pending)
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._by_call: dict[tuple[str, str], str] = {}
        self._batch_by_context: dict[str, str] = {}
        self._windows: OrderedDict[str, deque[float]] = OrderedDict()
        self._expired: list[ApprovalRequest] = []
        """Not yet taken. A request adds at most one beyond ``max_pending``, and the
        gateway takes them after each."""
        self._prompts = 0
        self._batched = 0
        self._auto_denied = 0

    # ---- ApprovalBroker --------------------------------------------------------

    def request(self, call_hash: str, call: ToolCall, decision: Decision) -> ApprovalRequest:
        self._sweep()
        if self._config.auto_deny:
            self._auto_denied += 1
            return replace(self._new(call_hash, call, decision), status="denied", auto_denied=True)
        existing = self._live_for(call_hash, call.context_id)
        if existing is not None:
            return existing.request
        if self._window_full(call.context_id):
            return self._batch(call, decision)
        self._windows[call.context_id].append(self._clock.monotonic())
        self._prompts += 1
        entry = self._hold(self._new(call_hash, call, decision), is_batch=False)
        self._by_call[(call_hash, call.context_id)] = entry.request.approval_id
        return entry.request

    def approve(self, approval_id: str) -> ApprovalRequest:
        return self._decide(approval_id, "approved")

    def deny(self, approval_id: str) -> ApprovalRequest:
        return self._decide(approval_id, "denied")

    def consume(self, approval_id: str, call_hash: str, context_id: str) -> bool:
        entry = self._refreshed(approval_id)
        if entry is None or entry.is_batch or entry.request.status != "approved":
            return False
        if entry.request.call_hash != call_hash or entry.request.context_id != context_id:
            return False
        entry.request = replace(entry.request, status="used")
        return True

    def pending(self) -> list[ApprovalRequest]:
        self._sweep()
        out = []
        for approval_id in list(self._entries):
            entry = self._refreshed(approval_id)
            if entry is not None and entry.request.status == "pending":
                out.append(entry.request)
        return out

    def take_expired(self) -> list[ApprovalRequest]:
        now = self._clock.monotonic()
        for entry in self._entries.values():  # in the order of their deadlines
            if entry.deadline > now:
                break
            self._expire_if_due(entry)
        taken, self._expired = self._expired, []
        return taken

    def seconds_to_expiry(self) -> float | None:
        live = (e.deadline for e in self._entries.values() if e.request.status in _LIVE)
        deadline = next(live, None)
        return None if deadline is None else max(0.0, deadline - self._clock.monotonic())

    # ---- queries ---------------------------------------------------------------

    def get(self, approval_id: str) -> ApprovalRequest | None:
        entry = self._refreshed(approval_id)
        return None if entry is None else entry.request

    def stats(self) -> BrokerStats:
        return BrokerStats(self._prompts, self._batched, self._auto_denied, len(self._entries))

    # ---- internals ---------------------------------------------------------------

    def _new(self, call_hash: str, call: ToolCall, decision: Decision) -> ApprovalRequest:
        now = self._clock.now()
        return ApprovalRequest(
            approval_id=secrets.token_hex(16),
            call_hash=call_hash,
            context_id=call.context_id,
            server_id=call.server_id,
            tool=call.tool,
            arguments=dict(call.arguments),
            decision=decision,
            created_at=now,
            expires_at=now + self._config.ttl_seconds,
            status="pending",
        )

    def _hold(self, request: ApprovalRequest, *, is_batch: bool) -> _Entry:
        entry = _Entry(request, self._clock.monotonic() + self._config.ttl_seconds, is_batch)
        self._entries[request.approval_id] = entry
        while len(self._entries) > self._max:
            self._drop(next(iter(self._entries)))
        return entry

    def _batch(self, call: ToolCall, decision: Decision) -> ApprovalRequest:
        self._batched += 1
        batch_id = self._batch_by_context.get(call.context_id)
        entry = self._refreshed(batch_id) if batch_id is not None else None
        if entry is not None and entry.request.status == "pending":
            entry.request = replace(entry.request, batched=entry.request.batched + 1)
            return entry.request
        summary = Decision(False, RULE_RATE_LIMIT, ErrorCode.APPROVAL_RATE_LIMITED, decision.path)
        marker = canonical_hash({"batch": call.context_id, "nonce": secrets.token_hex(8)})
        base = self._new(marker, call, summary)
        request = replace(base, arguments={}, batched=1)
        self._hold(request, is_batch=True)
        self._batch_by_context[call.context_id] = request.approval_id
        return request

    def _decide(self, approval_id: str, status: str) -> ApprovalRequest:
        entry = self._refreshed(approval_id)
        if entry is None:
            raise UnknownApprovalError(approval_id)
        if entry.request.status != "pending":
            raise ApprovalStateError(approval_id, entry.request.status)
        entry.request = replace(
            entry.request, status="approved" if status == "approved" else "denied"
        )
        return entry.request

    def _refreshed(self, approval_id: str) -> _Entry | None:
        entry = self._entries.get(approval_id)
        if entry is not None:
            self._expire_if_due(entry)
        return entry

    def _expire_if_due(self, entry: _Entry) -> None:
        if self._clock.monotonic() >= entry.deadline:
            self._expire(entry)

    def _expire(self, entry: _Entry) -> None:
        if entry.request.status in _LIVE:
            entry.request = replace(entry.request, status="expired")
            self._expired.append(entry.request)

    def _live_for(self, call_hash: str, context_id: str) -> _Entry | None:
        approval_id = self._by_call.get((call_hash, context_id))
        entry = self._refreshed(approval_id) if approval_id is not None else None
        if entry is None or entry.request.status not in _LIVE:
            return None
        return entry

    def _window_full(self, context_id: str) -> bool:
        window = self._windows.get(context_id)
        if window is None:
            window = deque()
            self._windows[context_id] = window
            while len(self._windows) > self._max:
                self._windows.popitem(last=False)
        self._windows.move_to_end(context_id)
        horizon = self._clock.monotonic() - WINDOW_SECONDS
        while window and window[0] <= horizon:
            window.popleft()
        return len(window) >= self._config.per_minute

    def _sweep(self) -> None:
        now = self._clock.monotonic()
        grace = self._config.ttl_seconds
        while self._entries:
            approval_id, entry = next(iter(self._entries.items()))
            if entry.deadline + grace > now:
                break
            self._drop(approval_id)
        horizon = now - WINDOW_SECONDS
        while self._windows:
            context_id, window = next(iter(self._windows.items()))
            if window and window[-1] > horizon:
                break
            del self._windows[context_id]

    def _drop(self, approval_id: str) -> None:
        entry = self._entries.pop(approval_id)
        self._expire(entry)
        request = entry.request
        key = (request.call_hash, request.context_id)
        if self._by_call.get(key) == approval_id:
            del self._by_call[key]
        if self._batch_by_context.get(request.context_id) == approval_id:
            del self._batch_by_context[request.context_id]
