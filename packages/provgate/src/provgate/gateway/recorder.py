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
from dataclasses import dataclass

from mcp_relay.types import JsonObject, JsonValue, ToolCall

from provgate.audit.record import AuditKind
from provgate.errors import ErrorCode
from provgate.gateway.events import EventBus
from provgate.gateway.labeljson import label_json
from provgate.labelmap import LabelMap
from provgate.labels import Label
from provgate.policy.kernel import Declassification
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


@dataclass(frozen=True, slots=True)
class DeclassifyRecord:
    """One recipient the user named that a forwarded call relied on (ADR 0063)."""

    decision_id: str
    context_id: str
    server: str
    tool: str
    found: Declassification


def flow_json(path: Sequence[FlowStep], redactor: Redactor) -> list[JsonValue]:
    """Flow steps as JSON, their source and reason text redacted: a P-F reason
    names the recipients, and a recipient can hold a secret value."""
    return [
        {
            "source": redactor.redact_text(s.source),
            "label": label_json(s.label),
            "reason": redactor.redact_text(s.reason),
        }
        for s in path
    ]


class Recorder:
    __slots__ = ("_audit", "_bus", "_redactor")

    def __init__(self, audit: AuditSink, bus: EventBus, redactor: Redactor) -> None:
        self._audit = audit
        self._bus = bus
        self._redactor = redactor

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
            "control_label": label_json(record.control_label),
            "arg_labels": {a.path: label_json(a.label) for a in record.arg_labels},
            "path": flow_json(decision.path, self._redactor),
        }
        self._audit.append(AuditKind.DECISION.value, {**fields, "call_hash": record.call_hash})
        self._bus.publish("decision", fields)

    def declassified(self, record: DeclassifyRecord, call_hash: str) -> None:
        """Audit only: the recipient, redacted, and the inputs it was made a reader of."""
        values: list[JsonValue] = [
            {"source": source, "label": label_json(label)} for source, label in record.found.inputs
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

    def pin_blocked(self, decision_id: str, call: ToolCall, code: ErrorCode) -> None:
        """A call the pin gate refused: a decision with rule ``pin:changed`` or
        ``pin:not-pinned`` and no labels, since none were computed."""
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
        self._audit.append(AuditKind.DECISION.value, fields)
        self._bus.publish("decision", dict(fields))

    def labelled(self, context_id: str, server: str, tool: str, labels: LabelMap) -> None:
        fields: JsonObject = {
            "context_id": context_id,
            "server": server,
            "tool": tool,
            "whole": label_json(labels.whole_label()),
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
