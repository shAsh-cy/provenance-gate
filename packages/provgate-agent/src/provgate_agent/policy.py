"""The sink rules P-T and P-F as the runtime applies them before sending a call.

Responsibility: adapt the gateway kernel (:mod:`provgate.policy.kernel`) to the
runtime. Recipient extraction, P-T and P-F are the kernel's own functions,
applied to a mode A request (argument labels keyed ``$['<name>']``, ``pc`` as
the control label), so the runtime's pre-check and the gateway decide the same
way. Each offending input of a kernel decision becomes one :class:`Violation`
named by its argument or ``pc``. The gateway remains the enforcement point;
this check lets the runtime ask for approval, or stop, before spending a call.
This module must not decide anything itself, combine labels or perform I/O.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from provgate.canonical import JsonValue
from provgate.config import ToolSpec
from provgate.errors import ErrorCode
from provgate.jsonpath import format_path
from provgate.labels import Label
from provgate.policy.kernel import (
    CompiledSink,
    check_permitted_flow,
    check_trusted_action,
    extract_recipients,
)
from provgate.ports import ArgLabel, Decision, PolicyRequest

PC_SOURCE = "pc"


@dataclass(frozen=True, slots=True)
class Violation:
    rule: str
    """The kernel rule, ``kernel:P-T`` or ``kernel:P-F``."""
    code: ErrorCode
    source: str
    """The argument name, or ``pc``."""
    label: Label
    reason: str


@dataclass(frozen=True, slots=True)
class CallLabels:
    """What the kernel decides a call on: argument labels by name and ``pc``."""

    args: Mapping[str, Label]
    pc: Label


def recipients_of(sink: CompiledSink, arguments: JsonValue) -> tuple[str, ...]:
    """Recipients named by the call's arguments, as the gateway extracts them."""
    return extract_recipients(sink, arguments)


def recipients_known(sink: CompiledSink, present: Collection[str], known: Collection[str]) -> bool:
    """Whether every recipient selector reads only arguments whose value is known.

    ``present`` names every argument of the call, ``known`` those with a literal
    value. A selector rooted at an argument that is present but not known (or at
    the whole argument object while any argument is unknown) cannot be read
    before the call runs.
    """
    unknown = set(present) - set(known)
    for selector in sink.recipients:
        head = selector.path[0] if selector.path else None
        if (head is None and unknown) or head in unknown:
            return False
    return True


def violations(
    spec: ToolSpec, sink: CompiledSink, labels: CallLabels, recipients: tuple[str, ...]
) -> tuple[Violation, ...]:
    """Every P-T and P-F violation of one call, in a stable order."""
    request = _request(spec, labels, recipients)
    decisions = (
        check_trusted_action(sink, request, "pc"),
        check_permitted_flow(sink, request, "pc"),
    )
    return tuple(v for d in decisions for v in _adapt(d, labels))


def trusted_action_violations(
    spec: ToolSpec, sink: CompiledSink, labels: CallLabels
) -> tuple[Violation, ...]:
    """The P-T violations of one call; used when its recipients are not known yet."""
    return _adapt(check_trusted_action(sink, _request(spec, labels, ()), "pc"), labels)


def _request(spec: ToolSpec, labels: CallLabels, recipients: tuple[str, ...]) -> PolicyRequest:
    args = tuple(
        ArgLabel(format_path((name,)), label) for name, label in sorted(labels.args.items())
    )
    return PolicyRequest(
        server_id="",
        tool="",
        spec=spec,
        arg_labels=args,
        control_label=labels.pc,
        recipients=recipients,
        principal="",
    )


def _adapt(decision: Decision, labels: CallLabels) -> tuple[Violation, ...]:
    """One violation per offending input; a denial without a path still yields one."""
    if decision.allowed:
        return ()
    code = decision.code or ErrorCode.DENIED_POLICY
    if not decision.path:
        return (Violation(decision.rule, code, PC_SOURCE, labels.pc, decision.rule),)
    paths = {format_path((name,)): name for name in labels.args}
    return tuple(
        Violation(decision.rule, code, _source(step.source, paths), step.label, step.reason)
        for step in decision.path
    )


def _source(source: str, paths: Mapping[str, str]) -> str:
    """The argument name of a kernel flow step, or ``pc``; the kernel text otherwise."""
    if source == PC_SOURCE:
        return PC_SOURCE
    for path, name in paths.items():
        if source.endswith(path):
            return name
    return source
