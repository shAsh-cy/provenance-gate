"""Audit records and live events for what the gateway decides.

Responsibility: turn decisions, result labels, approvals, context resets and
pin observations into audit records (``AuditSink``) and events (``EventBus``)
with the shapes of ``schemas/events.schema.json``. Audit bodies carry labels,
rules, codes and hashes, not call arguments or result content; arguments
shown in approval events, the source and reason text of every flow step (a
P-F reason names the recipients), and the recipient named in a
``declassify`` record, pass through the secret redactor. It must not decide
anything.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from mcp_relay.types import JsonObject, JsonValue, ToolCall

from provgate.audit.record import AuditKind
from provgate.errors import ErrorCode
from provgate.gateway.events import EventBus
from provgate.gateway.labeljson import label_json
from provgate.gateway.stages import NOT_TIMED, StageTimes, stage_reports
from provgate.labelmap import LabelMap
from provgate.labels import Integrity, Label, Readers
from provgate.policy.kernel import Declassification, argument_name
from provgate.ports import (
    ApprovalRequest,
    ArgLabel,
    AuditSink,
    Decision,
    FlowStep,
    PinStatus,
)
from provgate.secrets.redactor import Redactor


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    decision_id: str
    context_id: str
    server: str
    tool: str
    decision: Decision
    control_label: Label
    arg_labels: tuple[ArgLabel, ...]
    """The argument labels the policy decided on, so a replay gives the same verdict."""
    call_hash: str
    content_args: tuple[str, ...] = ()
    """Content arguments of untrusted origin the call carries (ADR 0076)."""
    sink_digest: str | None = None
    """SHA-256 of the sink fields that decided, argument roles included (audit only)."""
    approved: bool = False
    """A consumed approval stood in for P-T and P-F."""
    times: StageTimes = NOT_TIMED


@dataclass(frozen=True, slots=True)
class DeclassifyRecord:
    """One recipient the user named that a forwarded call relied on (ADR 0063)."""

    decision_id: str
    context_id: str
    server: str
    tool: str
    found: Declassification


def shown_label(label: Label, redactor: Redactor) -> JsonObject:
    """A label for an event, the audit log or an approval. A reader's name may come from a
    tool result or a client and hold a secret; names that become equal are listed once."""
    names = label.readers.sorted()
    if names is None:
        return label_json(label)
    readers = Readers(frozenset(redactor.redact_text(name) for name in names))
    return label_json(replace(label, readers=readers))


def flow_json(path: Sequence[FlowStep], redactor: Redactor) -> list[JsonValue]:
    """Flow steps as JSON, their source and reason text redacted: a P-F reason
    names the recipients, and a recipient can hold a secret value."""
    return [
        {
            "source": redactor.redact_text(s.source),
            "label": shown_label(s.label, redactor),
            "reason": redactor.redact_text(s.reason),
        }
        for s in path
    ]


ORIGINS = {
    Integrity.TRUSTED_USER: "user",
    Integrity.TRUSTED_TOOL: "trusted_tool",
    Integrity.UNTRUSTED: "outside",
}
"""Who wrote a value, as far as its label says: the user, a tool the operator trusts, or
anyone else. The gateway does not know which file or message it came from."""


def origins_json(labels: Sequence[ArgLabel], redactor: Redactor) -> list[JsonValue]:
    """Arguments of a call with their label and origin (ADR 0076). The name of an argument
    without a declared role is the client's text, so names are redacted."""
    return [
        {
            "arg": redactor.redact_text(argument_name(a.path) or ""),
            "label": shown_label(a.label, redactor),
            "origin": ORIGINS[a.label.integrity],
        }
        for a in labels
    ]


def argument_fields(decision: Decision, redactor: Redactor) -> JsonObject:
    """What an approval says about the arguments of the call, and which decision asked.
    A request that stands for several calls names no decision."""
    fields: JsonObject = {
        "content_args": list(decision.content_args),
        "content_labels": origins_json(decision.content_labels, redactor),
        "authority_labels": origins_json(decision.authority_labels, redactor),
    }
    return {**fields, "decision_id": decision.decision_id} if decision.decision_id else fields


def arg_labels_json(labels: Sequence[ArgLabel], redactor: Redactor) -> JsonObject:
    """Labels by path. An argument name is the client's text and may hold a secret, so
    the path is redacted; names that become equal share the join of their labels."""
    joined: dict[str, Label] = {}
    for a in labels:
        path = redactor.redact_text(a.path)
        joined[path] = joined[path].join(a.label) if path in joined else a.label
    return {path: shown_label(label, redactor) for path, label in joined.items()}


class Recorder:
    __slots__ = ("_audit", "_bus", "_redactor")

    def __init__(self, audit: AuditSink, bus: EventBus, redactor: Redactor) -> None:
        self._audit = audit
        self._bus = bus
        self._redactor = redactor

    def mark(self) -> float | None:
        """See :meth:`EventBus.mark`: None unless someone subscribes to events."""
        return self._bus.mark()

    def micros_since(self, mark: float | None) -> float | None:
        return self._bus.micros_since(mark)

    def _publish_decision(
        self, fields: JsonObject, decision: Decision, approved: bool, times: StageTimes
    ) -> None:
        """The decision event: the record's fields and a report of every stage, built
        only when someone subscribes."""
        if self._bus.subscriber_count() == 0:
            return
        inputs = [self._redactor.redact_text(s.source) for s in decision.path]
        stages = stage_reports(decision, inputs, approved=approved, times=times)
        self._bus.publish("decision", {**fields, "stages": stages})

    def decision(self, record: DecisionRecord) -> None:
        decision = record.decision
        fields: JsonObject = {
            "decision_id": record.decision_id,
            "context_id": record.context_id,
            "server": record.server,
            "tool": record.tool,
            "allowed": decision.allowed,
            "rule": decision.rule,
            "code": None if decision.code is None else decision.code.value,
            "control_label": shown_label(record.control_label, self._redactor),
            "arg_labels": arg_labels_json(record.arg_labels, self._redactor),
            "content_args": list(record.content_args),
            "path": flow_json(decision.path, self._redactor),
        }
        mark = self.mark()
        proof: JsonObject = {"call_hash": record.call_hash, "sink_digest": record.sink_digest}
        self._audit.append(AuditKind.DECISION.value, {**fields, **proof})
        times = replace(record.times, audit=self.micros_since(mark))
        self._publish_decision(fields, decision, record.approved, times)

    def declassified(self, record: DeclassifyRecord, call_hash: str) -> None:
        """Audit only: the recipient, redacted, and the inputs it was made a reader of."""
        values: list[JsonValue] = [
            {
                "source": self._redactor.redact_text(source),
                "label": shown_label(label, self._redactor),
            }
            for source, label in record.found.inputs
        ]
        self._audit.append(
            AuditKind.DECLASSIFY.value,
            {
                "decision_id": record.decision_id,
                "context_id": record.context_id,
                "server": record.server,
                "tool": record.tool,
                "recipient": self._redactor.redact_json(record.found.recipient),
                "values": values,
                "call_hash": call_hash,
            },
        )

    def outcome_unknown(self, decision_id: str, call: ToolCall, call_hash: str) -> None:
        """Audit only: the call was forwarded and the gateway stopped before its answer."""
        self._audit.append(
            AuditKind.OUTCOME.value,
            {
                "decision_id": decision_id,
                "context_id": call.context_id,
                "server": call.server_id,
                "tool": call.tool,
                "code": ErrorCode.OUTCOME_UNKNOWN.value,
                "call_hash": call_hash,
            },
        )

    def pin_blocked(
        self, decision_id: str, call: ToolCall, code: ErrorCode, micros: float | None = None
    ) -> None:
        """A call the pin gate refused: a decision with rule ``pin:changed`` or
        ``pin:not-pinned`` and no labels, since none were computed. ``micros`` is
        the time the gate took, when it was measured."""
        rule = "pin:changed" if code is ErrorCode.TOOL_CHANGED else "pin:not-pinned"
        fields: JsonObject = {
            "decision_id": decision_id,
            "context_id": call.context_id,
            "server": call.server_id,
            "tool": call.tool,
            "allowed": False,
            "rule": rule,
            "code": code.value,
            "path": [],
        }
        mark = self.mark()
        self._audit.append(AuditKind.DECISION.value, fields)
        times = StageTimes(pin=micros, audit=self.micros_since(mark))
        self._publish_decision(fields, Decision(False, rule, code), False, times)

    def labelled(self, context_id: str, server: str, tool: str, labels: LabelMap) -> None:
        fields: JsonObject = {
            "context_id": context_id,
            "server": server,
            "tool": tool,
            "whole": shown_label(labels.whole_label(), self._redactor),
            "paths": len(labels.entries),
        }
        self._bus.publish("label", fields)

    def approval_requested(self, request: ApprovalRequest) -> None:
        audit: JsonObject = {
            "approval_id": request.approval_id,
            "call_hash": request.call_hash,
            "context_id": request.context_id,
            "server": request.server_id,
            "tool": request.tool,
            "rule": request.decision.rule,
            "status": request.status,
            "expires_at_ms": round(request.expires_at * 1000),
            "batched": request.batched,
        }
        self._audit.append(AuditKind.APPROVAL.value, audit)
        if request.status != "pending":
            self._bus.publish(
                "approval_resolved",
                {"approval_id": request.approval_id, "status": request.status},
            )
            return
        kept = {
            key: value for key, value in audit.items() if key not in {"status", "expires_at_ms"}
        }
        event: JsonObject = kept | {
            "expires_at": request.expires_at,
            "arguments": self._redactor.redact_json(request.arguments),
            **argument_fields(request.decision, self._redactor),
            "path": flow_json(request.decision.path, self._redactor),
        }
        self._bus.publish("approval_requested", event)

    def approval_resolved(
        self, approval_id: str, status: str, call_hash: str, by: str = "gateway"
    ) -> None:
        """``by`` names who resolved it: ``client:<id>`` for an operator token, or
        ``gateway`` when the gateway itself consumed or expired it."""
        self._audit.append(
            AuditKind.APPROVAL.value,
            {"approval_id": approval_id, "status": status, "call_hash": call_hash, "by": by},
        )
        self._bus.publish("approval_resolved", {"approval_id": approval_id, "status": status})

    def context_reset(self, context_id: str) -> None:
        self._audit.append(AuditKind.CONTEXT_RESET.value, {"context_id": context_id})
        self._bus.publish("context_reset", {"context_id": context_id})

    def pin(self, status: PinStatus) -> None:
        changes: list[JsonValue] = [
            {"tool": c.tool, "change": c.change, "fields": list(c.fields)} for c in status.changes
        ]
        body: JsonObject = {
            "server": status.server_id,
            "state": status.state,
            "identity_changed": status.identity_changed,
            "changes": changes,
        }
        self._audit.append(AuditKind.PIN.value, body)
