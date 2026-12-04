"""The sink rules P-T and P-F as the runtime applies them before sending a call.

Responsibility: given a tool's sink spec, the labels of a call's arguments, the
``pc`` label and the recipients named by the arguments, list every violation of
P-T (trusted action: a consequential sink needs every argument and ``pc`` at or
above its required integrity) and P-F (permitted flow: every argument's readers
include every recipient; an open-world sink accepts only public data readable
by anyone). The gateway remains the enforcement point; this check lets the
runtime ask for approval, or stop, before spending a call. This module must
not combine labels other than through ``Label.join`` and must not perform I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from provgate.canonical import JsonObject
from provgate.config import RecipientArg, ToolSpec
from provgate.errors import ErrorCode
from provgate.jsonpath import get, parse
from provgate.labels import Confidentiality, Integrity, Label

PC_SOURCE = "pc"
Rule = Literal["kernel:P-T", "kernel:P-F"]


@dataclass(frozen=True, slots=True)
class Violation:
    rule: Rule
    code: ErrorCode
    source: str
    """The argument name, or ``pc``."""
    label: Label
    reason: str


def recipients_of(spec: ToolSpec, arguments: JsonObject) -> tuple[str, ...]:
    """Recipients named by the call's arguments, sorted and unique."""
    found: set[str] = set()
    for recipient in spec.recipient_args:
        found.update(_recipient_values(recipient, arguments))
    return tuple(sorted(found))


def _recipient_values(recipient: RecipientArg, arguments: JsonObject) -> list[str]:
    try:
        node = get(arguments, parse(recipient.path))
    except KeyError:
        return []
    values = node if isinstance(node, list) else [node]
    out = [_extract(recipient, v) for v in values if isinstance(v, str)]
    return [v for v in out if v]


def _extract(recipient: RecipientArg, value: str) -> str:
    match recipient.extract:
        case "value":
            return value
        case "url_host":
            return _host(value)
        case "email_domain":
            return value.rpartition("@")[2].lower()


def _host(value: str) -> str:
    try:
        return (urlsplit(value).hostname or "").lower()
    except ValueError:
        return ""


def violations(
    spec: ToolSpec,
    arg_labels: Mapping[str, Label],
    pc: Label,
    recipients: tuple[str, ...],
) -> tuple[Violation, ...]:
    """Every P-T and P-F violation of one call, in a stable order."""
    found: list[Violation] = []
    if spec.consequential:
        found.extend(_trusted_action(spec, arg_labels, pc))
    found.extend(_permitted_flow(spec, arg_labels, recipients))
    return tuple(found)


def _trusted_action(spec: ToolSpec, arg_labels: Mapping[str, Label], pc: Label) -> list[Violation]:
    required = Integrity.from_wire(spec.required_integrity)
    sources = [*sorted(arg_labels.items()), (PC_SOURCE, pc)]
    return [
        Violation("kernel:P-T", ErrorCode.DENIED_TRUSTED_ACTION, name, label, "integrity")
        for name, label in sources
        if label.integrity < required
    ]


def _permitted_flow(
    spec: ToolSpec, arg_labels: Mapping[str, Label], recipients: tuple[str, ...]
) -> list[Violation]:
    found: list[Violation] = []
    for name, label in sorted(arg_labels.items()):
        if not label.readers.includes(recipients):
            found.append(Violation("kernel:P-F", ErrorCode.DENIED_FLOW, name, label, "readers"))
        elif spec.open_world and not _open_world_ok(label):
            found.append(Violation("kernel:P-F", ErrorCode.DENIED_FLOW, name, label, "open_world"))
    return found


def _open_world_ok(label: Label) -> bool:
    return label.confidentiality == Confidentiality.PUBLIC and label.readers.is_any
