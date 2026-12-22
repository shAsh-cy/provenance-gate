"""The policy and approval stage of the interceptor chain.

Responsibility: for each call, build a ``PolicyRequest`` (argument labels and
control label from the mode strategy, recipients from the compiled table),
ask the ``PolicyEngine``, record the decision, and either forward the call
or answer with a fixed denial. An approvable denial asks the
``ApprovalBroker`` for an approval and names it in
``_meta[wire.APPROVAL_REQUEST]``, also when the broker already holds an
approved request for the same call (the client resent it without the id). A
request the broker refused at once (``auto_deny``) keeps the original code
and is named in ``_meta[wire.APPROVAL_AUTO_DENIED]``. A call that carries
``_meta[wire.APPROVAL_ID]`` is forwarded without a policy check only when
``ApprovalBroker.consume`` accepts that id for this exact call hash and
context; otherwise it is decided as usual. A forwarded call whose approval
was consumed carries the approval id in ``_meta[wire.APPROVAL_USED]``. The call hash covers the
argument labels the policy decides on (``CallLabels.decided_on``), the control
label and the ``_meta`` that is forwarded upstream, so an approval covers
exactly what the server receives and the labels it was asked for. The
decision record carries the same argument labels, so replaying the policy on
a record gives its verdict. Gateway keys are removed from the
request ``_meta`` before it goes upstream, and the decision and context ids
are added to the result. In mode A the request carries the recipients the
user named (``Endorsement``, ADR 0063); a call that P-F allowed only because
of one is recorded as a ``declassify`` audit record per recipient, naming
the decision, the recipient and the inputs whose readers it was added to.
A forwarded call that the gateway cut off when it stopped gets an ``outcome``
record after its decision.
Untrusted ``content`` arguments (ADR 0076, mode A) are named in the decision
record; the approval request shows the label of every ``content`` argument. It
must never approve anything itself.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace

from mcp_relay.interceptor import CallNext
from mcp_relay.types import JsonObject, ToolCall, ToolDef, ToolResult
from mcp_relay.wire import strip_hop_meta

from provgate import wire
from provgate.audit.writer import AuditClosedError, AuditWriteError
from provgate.errors import ErrorCode, ProvgateError
from provgate.gateway.denials import APPROVABLE, denial
from provgate.gateway.expiry import ExpiryWatch
from provgate.gateway.modes import CARRIED, CallLabels, ControlLabels, upstream_meta
from provgate.gateway.recipients import Endorsement, NoEndorsement, RecipientTable
from provgate.gateway.recorder import DecisionRecord, DeclassifyRecord, Recorder
from provgate.gateway.resethint import ResetHint
from provgate.gateway.seams import CallHasher, IdSource
from provgate.gateway.stages import NOT_TIMED, PIN_MICROS, StageTimes
from provgate.labelers.registry import LabelerRegistry
from provgate.policy.kernel import (
    RULE_PT,
    ControlSource,
    authority_labels,
    content_labels,
    declassifications,
    untrusted_content,
    waived_flow,
)
from provgate.ports import ApprovalBroker, Decision, PolicyEngine, PolicyRequest

_log = logging.getLogger(__name__)
_OPEN = ("pending", "approved")
"""Request statuses a client is told to wait for or to use."""


class PolicyStage:
    __slots__ = (
        "_approvals",
        "_control",
        "_control_source",
        "_endorsement",
        "_expiry",
        "_hasher",
        "_hint",
        "_ids",
        "_policy",
        "_principal",
        "_recipients",
        "_recorder",
        "_registry",
    )

    def __init__(
        self,
        *,
        registry: LabelerRegistry,
        recipients: RecipientTable,
        control: ControlLabels,
        policy: PolicyEngine,
        approvals: ApprovalBroker,
        expiry: ExpiryWatch,
        hasher: CallHasher,
        recorder: Recorder,
        ids: IdSource,
        principal: str,
        control_source: ControlSource,
        endorsement: Endorsement | None = None,
        hint: ResetHint | None = None,
    ) -> None:
        """``endorsement`` None endorses no recipient (mode B, or turned off). ``hint``
        None leaves refusals as they are (mode A has no contexts to reset).
        ``control_source`` names the control label: ``pc`` in mode A, ``context`` in B."""
        self._control_source = control_source
        self._hint = hint
        self._endorsement = endorsement if endorsement is not None else NoEndorsement()
        self._registry = registry
        self._recipients = recipients
        self._control = control
        self._policy = policy
        self._approvals = approvals
        self._expiry = expiry
        self._hasher = hasher
        self._recorder = recorder
        self._ids = ids
        self._principal = principal

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return list(tools)

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        mark = self._recorder.mark()
        labels = self._control.labels_for(call)
        times = NOT_TIMED
        if mark is not None:
            times = StageTimes(PIN_MICROS.get(), self._recorder.micros_since(mark))
        forwarded = replace(call, meta=upstream_meta(call.meta))
        # Not hashed: what the relay drops before the upstream, such as a request's number.
        hashed = replace(forwarded, meta=strip_hop_meta(forwarded.meta))
        call_hash = self._hasher(hashed, labels.decided_on(), labels.control)
        decision_id = self._ids.new_id()
        approval_id = call.meta.get(wire.APPROVAL_ID)
        request = self._request(call, labels)
        used: JsonObject = {}
        if isinstance(approval_id, str) and self._approvals.consume(
            approval_id, call_hash, call.context_id
        ):
            self._recorder.approval_resolved(approval_id, "used", call_hash)
            decision = self._policy.decide_approved(request)
            used = {wire.APPROVAL_USED: approval_id}
        else:
            decision = self._policy.decide(request)
            if self._hint is not None:
                decision = self._hint.explain(decision, call.context_id)
        content = untrusted_content(request.spec, labels.by_argument())
        self._recorder.decision(
            DecisionRecord(
                decision_id=decision_id,
                context_id=call.context_id,
                server=call.server_id,
                tool=call.tool,
                decision=decision,
                control_label=labels.control,
                arg_labels=labels.decided_on(),
                call_hash=call_hash,
                content_args=content,
                sink_digest=self._recipients.digest(call),
                approved=bool(used),
                times=times,
            )
        )
        if decision.allowed and not used:
            self._declassified(call, request, decision_id, call_hash)
        if decision.allowed:
            result = await self._forward(forwarded, labels, call_next)
            if result.meta.get(wire.ERROR_CODE) == ErrorCode.OUTCOME_UNKNOWN.value:
                self._outcome_unknown(call, decision_id, call_hash)
            ids: JsonObject = {wire.DECISION_ID: decision_id, wire.CONTEXT_ID: call.context_id}
            return result.with_meta({**ids, **used})
        by_argument = labels.by_argument()
        waived = waived_flow(request, self._control_source) if decision.rule == RULE_PT else ()
        decision = replace(
            decision,
            path=(*decision.path, *waived),
            content_args=content,
            content_labels=content_labels(request.spec, by_argument),
            authority_labels=authority_labels(request.spec, by_argument),
            decision_id=decision_id,
        )
        return self._deny(call, decision, decision_id, call_hash)

    async def _forward(self, call: ToolCall, labels: CallLabels, call_next: CallNext) -> ToolResult:
        """Send the call on; the labelling stage reads what its arguments carried."""
        token = CARRIED.set(labels.carried())
        try:
            return await call_next(call)
        finally:
            CARRIED.reset(token)

    def _request(self, call: ToolCall, labels: CallLabels) -> PolicyRequest:
        return PolicyRequest(
            server_id=call.server_id,
            tool=call.tool,
            spec=self._registry.lookup(call.server_id, call.tool).spec,
            arg_labels=labels.decided_on(),
            control_label=labels.control,
            recipients=self._recipients.recipients(call),
            principal=self._principal,
            endorsed_recipients=self._endorsement.endorsed(call, labels),
        )

    def _declassified(
        self, call: ToolCall, request: PolicyRequest, decision_id: str, call_hash: str
    ) -> None:
        if not request.endorsed_recipients:
            return
        for found in declassifications(request, "pc"):
            self._recorder.declassified(
                DeclassifyRecord(decision_id, call.context_id, call.server_id, call.tool, found),
                call_hash,
            )

    def _outcome_unknown(self, call: ToolCall, decision_id: str, call_hash: str) -> None:
        """The client is told in any case, also when the log takes no more records:
        closing the log then reports the loss."""
        try:
            self._recorder.outcome_unknown(decision_id, call, call_hash)
        except (AuditWriteError, AuditClosedError):
            _log.error("the outcome of a call is not in the audit log")

    def _deny(
        self, call: ToolCall, decision: Decision, decision_id: str, call_hash: str
    ) -> ToolResult:
        refused = self._refuse(call, decision, decision_id, call_hash)
        return refused if self._hint is None else self._hint.add_to(refused, call.context_id)

    def _refuse(
        self, call: ToolCall, decision: Decision, decision_id: str, call_hash: str
    ) -> ToolResult:
        code = decision.code or ErrorCode.DENIED_POLICY
        if code not in APPROVABLE:
            return denial(code, decision_id, call.context_id)
        try:
            request = self._approvals.request(call_hash, call, decision)
        except ProvgateError as exc:
            return denial(exc.code, decision_id, call.context_id)
        self._recorder.approval_requested(request)
        self._expiry.watch()
        if request.auto_denied:
            refused = denial(code, decision_id, call.context_id)
            return refused.with_meta({wire.APPROVAL_AUTO_DENIED: request.approval_id})
        if request.status not in _OPEN:
            return denial(code, decision_id, call.context_id)
        result = denial(ErrorCode.APPROVAL_REQUIRED, decision_id, call.context_id)
        return result.with_meta({wire.APPROVAL_REQUEST: request.approval_id})
