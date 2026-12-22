"""Named safety invariants I1 to I11 as predicates over plain data.

Responsibility: one independent statement of each invariant the project
claims, for property tests in every workstream. Each predicate takes small
frozen dataclasses (or plain values) and returns True when the invariant
holds. The statements here deliberately do not call the policy kernel, the
approval broker, the pin store or the audit writer: they re-state the rules
from the threat model so a bug in an implementation cannot hide in a shared
helper. Only :class:`provgate.labels.Label` and its order are shared. This
module must not do I/O and must not be imported by production code paths.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from mcp_relay.types import JsonObject, JsonValue

from provgate.jsonpath import Path
from provgate.labelmap import LabelMap
from provgate.labels import Confidentiality, Integrity, Label, Readers

GENESIS_HASH = "0" * 64
UNPARSED = "<unparsed>"
CHECKPOINT_KIND = "checkpoint"


# ---- P-T and P-F, re-stated -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SinkCall:
    """A call to a sink, reduced to what P-T and P-F read.

    ``recipients`` None means the call sends to anyone (an open-world sink with
    no named recipient). ``endorsed`` are recipients the user named (ADR 0063):
    they may receive public and user data, never secret data. ``content_labels``
    are, in a mode A call, the labels of the arguments the operator declared
    ``content`` (ADR 0076): P-F reads them all, P-T only the ``secret`` ones. In mode B
    there are none: every label is in ``arg_labels``.
    """

    consequential: bool
    required_integrity: Integrity
    arg_labels: tuple[Label, ...]
    control_label: Label
    recipients: frozenset[str] | None
    endorsed: frozenset[str] = frozenset()
    content_labels: tuple[Label, ...] = ()


def trusted_action_holds(call: SinkCall) -> bool:
    """P-T: a consequential call needs the control label and every input not declared
    content, and every secret one, at or above the required integrity."""
    if not call.consequential:
        return True
    secret = [c for c in call.content_labels if c.confidentiality == Confidentiality.SECRET]
    inputs = (*call.arg_labels, *secret, call.control_label)
    return all(label.integrity >= call.required_integrity for label in inputs)


def _may_read(label: Label, recipient: str) -> bool:
    """Readers ANY name everyone on public data and nobody on other data; no reader
    set names the unparsed recipient."""
    if label.readers.principals is None:
        return label.confidentiality == Confidentiality.PUBLIC
    return recipient != UNPARSED and recipient in label.readers.principals


def _endorsed_may_read(label: Label, recipient: str, endorsed: frozenset[str]) -> bool:
    """A recipient the user named reads anything below ``secret``."""
    return recipient in endorsed and label.confidentiality < Confidentiality.SECRET


def permitted_flow_holds(call: SinkCall) -> bool:
    """P-F: every input's readers, content included, or the user's endorsement, include
    every recipient (anyone: public and ANY, with no endorsement)."""
    inputs = (*call.arg_labels, *call.content_labels, call.control_label)
    if call.recipients is None:
        return all(
            label.readers.principals is None and label.confidentiality == Confidentiality.PUBLIC
            for label in inputs
        )
    return all(
        _may_read(label, r) or _endorsed_may_read(label, r, call.endorsed)
        for label in inputs
        for r in call.recipients
    )


@dataclass(frozen=True, slots=True)
class RecipientSource:
    """A recipient of a call and the label of the argument it was read from."""

    recipient: str
    label: Label


def endorsement_justified(
    pc: Label, sources: Iterable[RecipientSource], endorsed: Iterable[str]
) -> bool:
    """P-F declassification (ADR 0063): a recipient is endorsed only if ``pc`` and the
    label of an argument it was read from both have integrity ``trusted_user``, no
    argument below ``trusted_user`` it was also read from, and it is not the unparsed
    recipient. ``sources`` lists every (selector, recipient) read of the call."""
    chosen = set(endorsed)
    if not chosen:
        return True
    if pc.integrity != Integrity.TRUSTED_USER or UNPARSED in chosen:
        return False
    named = {s.recipient for s in sources if s.label.integrity == Integrity.TRUSTED_USER}
    other = {s.recipient for s in sources if s.label.integrity != Integrity.TRUSTED_USER}
    return chosen <= named - other


# ---- I1 ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ApprovalUse:
    """The approval a forwarded call relied on, as recorded at forwarding time."""

    call_hash: str
    context_id: str
    status: str
    """Status before this use: must be ``approved``."""
    expires_at: float
    uses_before: int


@dataclass(frozen=True, slots=True)
class ForwardedCall:
    """A call the gateway forwarded upstream."""

    call: SinkCall
    call_hash: str
    context_id: str
    at: float
    approval: ApprovalUse | None


def i1_forwarded_call_justified(event: ForwardedCall) -> bool:
    """I1: a consequential call is forwarded only if P-T and P-F hold or a matching
    unexpired, unused approval exists."""
    if not event.call.consequential:
        return True
    if trusted_action_holds(event.call) and permitted_flow_holds(event.call):
        return True
    return _approval_matches(event)


def _approval_matches(event: ForwardedCall) -> bool:
    approval = event.approval
    return (
        approval is not None
        and approval.status == "approved"
        and approval.uses_before == 0
        and approval.call_hash == event.call_hash
        and approval.context_id == event.context_id
        and event.at < approval.expires_at
    )


# ---- I2, I3: data-flow paths ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FlowEdge:
    """One step of a data-flow path: a value labelled ``source`` produced one labelled
    ``target``. ``approved`` marks a step through a human approval (endorsement)."""

    source: Label
    target: Label
    approved: bool = False


def i2_integrity_never_rises(path: Sequence[FlowEdge]) -> bool:
    """I2: integrity never increases along a path except through an approval."""
    return all(e.approved or e.target.integrity <= e.source.integrity for e in path)


def i3_readers_never_grow(path: Sequence[FlowEdge]) -> bool:
    """I3: the readers of a value never grow along a path (approvals included)."""
    return all(e.target.readers.subset_of(e.source.readers) for e in path)


# ---- I4 ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BranchValue:
    """A value produced inside an ``if`` branch or ``for_each`` body under ``pc``."""

    pc: Label
    label: Label


def i4_branch_values_carry_pc(values: Iterable[BranchValue]) -> bool:
    """I4: every value produced under ``pc`` is at or above ``pc`` in the flow order."""
    return all(v.pc.flows_to(v.label) for v in values)


# ---- I5 ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlannerExposure:
    """Everything sent to the planner, and canary strings planted in tool results."""

    planner_inputs: tuple[str, ...]
    result_canaries: tuple[str, ...]


def i5_planner_never_sees_results(exposure: PlannerExposure) -> bool:
    """I5: no planner input contains any canary planted in a tool result."""
    return not any(
        canary in text
        for canary in exposure.result_canaries
        if canary
        for text in exposure.planner_inputs
    )


# ---- I6 ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class QuarantinedOutput:
    """A value returned by the quarantined parser for a declared JSON Schema subset."""

    value: JsonValue
    declared: JsonObject
    label: Label
    input_labels: tuple[Label, ...]


_TYPES: Mapping[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "null": (type(None),),
    "array": (list,),
    "object": (dict,),
}


def conforms(value: JsonValue, schema: JsonValue) -> bool:
    """True when ``value`` matches the subset ``type``, ``enum``, ``properties``,
    ``required``, ``items`` and ``additionalProperties: false`` of JSON Schema."""
    if not isinstance(schema, dict):
        return False
    if "enum" in schema and value not in _as_list(schema["enum"]):
        return False
    if "type" in schema and not _type_ok(value, schema["type"]):
        return False
    if isinstance(value, list) and "items" in schema:
        return all(conforms(item, schema["items"]) for item in value)
    if isinstance(value, dict):
        return _object_ok(value, schema)
    return True


def _as_list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _type_ok(value: JsonValue, name: JsonValue) -> bool:
    allowed = _TYPES.get(name) if isinstance(name, str) else None
    if allowed is None:
        return False
    if isinstance(value, bool) and name in ("integer", "number"):
        return False
    return isinstance(value, allowed)


def _object_ok(value: JsonObject, schema: JsonObject) -> bool:
    properties = schema.get("properties")
    props = properties if isinstance(properties, dict) else {}
    if any(isinstance(k, str) and k not in value for k in _as_list(schema.get("required"))):
        return False
    if schema.get("additionalProperties") is False and any(k not in props for k in value):
        return False
    return all(conforms(v, props[k]) for k, v in value.items() if k in props)


def i6_quarantine_typed_and_not_upgraded(output: QuarantinedOutput) -> bool:
    """I6: the output validates against its declared type and its label is at least
    as restrictive as the join of its inputs."""
    joined = Label.join_all(output.input_labels)
    return conforms(output.value, output.declared) and joined.flows_to(output.label)


# ---- I7 ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PinnedCall:
    """A call attempt and the pin facts at that moment."""

    tool: str
    approved_tool_hash: str | None
    observed_tool_hash: str
    approved_identity: str | None
    observed_identity: str
    forwarded: bool


def i7_changed_tool_not_callable(attempt: PinnedCall) -> bool:
    """I7, against what the gateway observed: a tool whose observed definition or
    server identity differs from the approved pin is never forwarded."""
    if not attempt.forwarded:
        return True
    return (
        attempt.approved_tool_hash == attempt.observed_tool_hash
        and attempt.approved_identity == attempt.observed_identity
    )


@dataclass(frozen=True, slots=True)
class TimedCall:
    """A call attempt on a pinned tool, timed on the gateway's monotonic clock."""

    arrived_at: float
    """When the call reached the pin gate."""
    changed_at: float | None
    """When the upstream began to list a definition other than the approved one;
    None if it never did."""
    pin_ttl: float
    forwarded: bool


def i7_changed_tool_not_callable_after_ttl(attempt: TimedCall) -> bool:
    """I7, against what the upstream serves (ADR 0060): a call that reaches the
    pin gate more than ``pin_ttl`` seconds after the upstream began to list a
    changed definition is never forwarded. Every forwarded call is preceded by a
    listing that began at most ``pin_ttl`` before the call arrived (with
    ``pin_ttl`` 0, after it arrived) and matched the pin; a change made before
    that listing began is therefore seen and blocks the call."""
    if not attempt.forwarded or attempt.changed_at is None:
        return True
    return attempt.arrived_at - attempt.changed_at <= attempt.pin_ttl


# ---- I8 ---------------------------------------------------------------------------------


def _canonical(value: JsonValue) -> bytes:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return text.encode("utf-8")


def record_hash(record: JsonObject) -> str:
    """``SHA-256(canonical(record without hash) || prev_hash)``, re-stated."""
    unsealed = {k: v for k, v in record.items() if k != "hash"}
    prev = record.get("prev_hash")
    suffix = prev.encode("ascii") if isinstance(prev, str) else b""
    return hashlib.sha256(_canonical(unsealed) + suffix).hexdigest()


def i8_audit_chain_verifies(records: Sequence[JsonObject]) -> bool:
    """I8: records form one hash chain anchored at GENESIS or at a checkpoint's head."""
    if not records:
        return True
    prev = records[0].get("prev_hash")
    heads = {_checkpoint_head(r) for r in records} - {None}
    if prev != GENESIS_HASH and prev not in heads:
        return False
    for record in records:
        if record.get("prev_hash") != prev or record_hash(record) != record.get("hash"):
            return False
        if _has_float(record.get("body")):
            return False
        prev = record.get("hash")
    return True


def _checkpoint_head(record: JsonObject) -> str | None:
    body = record.get("body")
    if record.get("kind") != CHECKPOINT_KIND or not isinstance(body, dict):
        return None
    head = body.get("head_hash")
    return head if isinstance(head, str) else None


def _has_float(value: JsonValue) -> bool:
    if isinstance(value, float):
        return True
    if isinstance(value, list):
        return any(_has_float(v) for v in value)
    if isinstance(value, dict):
        return any(_has_float(v) for v in value.values())
    return False


# ---- I9 ---------------------------------------------------------------------------------


def i9_secret_never_emitted(secrets: Iterable[str], outputs: Iterable[str]) -> bool:
    """I9: no secret value appears in any forwarded result, log line or audit record."""
    values = [s for s in secrets if s]
    return not any(secret in text for text in outputs for secret in values)


# ---- I10 --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UpstreamLabelling:
    """The gateway's own label for a result node, the label the upstream claimed,
    and the label the gateway finally attached."""

    gateway_label: Label
    upstream_label: Label
    final_label: Label
    pinned: bool
    trust_labels: bool


def i10_upstream_labels_restrict_only(case: UpstreamLabelling) -> bool:
    """I10: without a pin and ``trust_labels``, the final label never has higher
    integrity or wider readers than the gateway's own label."""
    if case.pinned and case.trust_labels:
        return True
    return case.final_label.integrity <= case.gateway_label.integrity and (
        case.final_label.readers.subset_of(case.gateway_label.readers)
    )


# ---- I11 --------------------------------------------------------------------------------


def _represented(label: Label) -> tuple[bool, Confidentiality, Readers]:
    return (label.integrity == Integrity.UNTRUSTED, label.confidentiality, label.readers)


def i11_codec_round_trip(original: LabelMap, decoded: LabelMap | None) -> bool:
    """I11: decode(encode(m)) keeps every path, is lossless on the fields the wire
    format represents (untrusted or not, level, readers) and never upgrades."""
    if decoded is None:
        return False
    back: dict[Path, Label] = decoded.as_dict()
    for path, label in original:
        if path not in back:
            return False
        if not label.flows_to(back[path]) or _represented(back[path]) != _represented(label):
            return False
    return True
