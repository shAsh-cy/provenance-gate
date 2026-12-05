"""The policy kernel: trusted action (P-T) and permitted flow (P-F).

Responsibility: compile sink specs once (recipient selectors parsed to JSONPath
tuples), extract the recipients of a call from its arguments, and decide P-T
and P-F from labels alone. Each check returns a :class:`Decision` whose path
names every offending input with its label and a fixed reason. This module is
plain Python over the label lattice; it must not call Cedar, read the clock,
do I/O or cache decisions (the engine caches).

P-T: a call to a consequential sink is allowed only if every argument label and
the control label (``pc`` in mode A, the context label in mode B) have integrity
at or above the sink's ``required_integrity``.

P-F: a call is allowed only if the readers of every argument label and of the
control label include every recipient of the call (ADR 0014: the control label
takes part, because acting inside a branch on private data reveals it).
Readers ANY include every recipient only on public data; on ``user`` or
``secret`` data they include none (ADR 0049, :meth:`Label.readable_by`). A sink
with ``open_world`` and no recipient arguments sends to anyone: only labels that
are public and readable by ANY may flow there.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from provgate.canonical import JsonValue, canonical_hash
from provgate.config import RecipientArg, ToolSpec
from provgate.errors import ErrorCode
from provgate.jsonpath import Path, parse
from provgate.labels import Confidentiality, Integrity, Label
from provgate.ports import ArgLabel, Decision, FlowStep, PolicyRequest

RULE_PT = "kernel:P-T"
RULE_PF = "kernel:P-F"
RULE_KERNEL_OK = "kernel:allow"
UNPARSED_RECIPIENT = "<unparsed>"
"""Recipient used when a recipient argument cannot be read. No reader set names it."""

type ControlSource = Literal["pc", "context"]
type Extract = Literal["value", "url_host", "email_domain"]
type SinkKey = tuple[bool, str, tuple[RecipientArg, ...], bool]


@dataclass(frozen=True, slots=True)
class CompiledRecipient:
    """A recipient selector with its JSONPath parsed at load time."""

    path: Path
    extract: Extract


@dataclass(frozen=True, slots=True)
class CompiledSink:
    """The parts of a ToolSpec the kernel needs, compiled once."""

    consequential: bool
    required_integrity: Integrity
    recipients: tuple[CompiledRecipient, ...]
    open_world: bool
    digest: str
    """SHA-256 of the canonical sink fields; recorded in audit records."""


def sink_key(spec: ToolSpec) -> SinkKey:
    """The hashable sink fields of a spec: what P-T and P-F depend on."""
    return (spec.consequential, spec.required_integrity, spec.recipient_args, spec.open_world)


def compile_sink(spec: ToolSpec) -> CompiledSink:
    """Compile a sink spec. Raises JsonPathError on a bad selector (config already checks)."""
    recipients = tuple(CompiledRecipient(parse(r.path), r.extract) for r in spec.recipient_args)
    digest = canonical_hash(
        {
            "consequential": spec.consequential,
            "required_integrity": spec.required_integrity,
            "recipient_args": [[r.path, r.extract] for r in spec.recipient_args],
            "open_world": spec.open_world,
        }
    )
    return CompiledSink(
        consequential=spec.consequential,
        required_integrity=Integrity.from_wire(spec.required_integrity),
        recipients=recipients,
        open_world=spec.open_world,
        digest=digest,
    )


class SinkTable:
    """Compiled sinks keyed by their sink fields.

    Bound: at most ``capacity`` compiled sinks; least recently used evicted.
    A configuration has a fixed set of specs, so after load every lookup hits.
    """

    def __init__(self, capacity: int = 1024) -> None:
        self._capacity = max(1, capacity)
        self._sinks: OrderedDict[SinkKey, CompiledSink] = OrderedDict()

    def preload(self, specs: Iterable[ToolSpec]) -> None:
        for spec in specs:
            self.get(spec)

    def get(self, spec: ToolSpec) -> CompiledSink:
        key = sink_key(spec)
        sink = self._sinks.get(key)
        if sink is None:
            sink = compile_sink(spec)
            self._sinks[key] = sink
            if len(self._sinks) > self._capacity:
                self._sinks.popitem(last=False)
        return sink

    def __len__(self) -> int:
        return len(self._sinks)


# ---- recipients ----------------------------------------------------------------


_HOST = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?")
_LOCAL_PART = re.compile(r"[A-Za-z0-9.#$&'*+/=?^_`{|}~-]+")
_DOMAIN = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*")


def _plain_ascii(value: str) -> bool:
    """Printable ASCII without spaces or backslashes: what every parser reads alike."""
    return value.isascii() and value.isprintable() and " " not in value and "\\" not in value


def _url_host(value: str) -> str:
    """The host of a URL that every common parser reads the same way.

    WHATWG parsers (browsers, fetch libraries) treat a backslash as a slash,
    drop tabs and newlines, map some non-ASCII characters to delimiters and
    accept userinfo, while :func:`urlsplit` does not; a URL with any of these,
    a port that is not a number or a text that does not survive a split and
    rebuild could name a host other than the one read here, so it is unparsed.
    """
    if not _plain_ascii(value):
        return UNPARSED_RECIPIENT
    try:
        parts = urlsplit(value)
        _ = parts.port  # raises ValueError on a port that is not a number
    except ValueError:
        return UNPARSED_RECIPIENT
    host = parts.hostname
    if host is None or "@" in parts.netloc or parts.geturl() != value:
        return UNPARSED_RECIPIENT
    if parts.netloc.startswith("["):
        return host if ":" in host else UNPARSED_RECIPIENT
    return host if _HOST.fullmatch(host) else UNPARSED_RECIPIENT


def _email_domain(value: str) -> str:
    """The domain of one plain ``local@domain`` address.

    Lists (``,`` ``;``), display names (``<>``), quoted or commented local
    parts, whitespace, source routes (``%`` ``!``) and domain literals are
    read differently by different mail software, so they are unparsed.
    """
    local, at, domain = value.partition("@")
    if not at or not _LOCAL_PART.fullmatch(local):
        return UNPARSED_RECIPIENT
    domain = domain.lower()
    return domain if _DOMAIN.fullmatch(domain) else UNPARSED_RECIPIENT


def _extract_one(value: JsonValue, extract: Extract) -> str:
    if not isinstance(value, str):
        return UNPARSED_RECIPIENT
    if extract == "url_host":
        return _url_host(value)
    if extract == "email_domain":
        return _email_domain(value)
    return value


def _values_at(arguments: JsonValue, path: Path) -> list[JsonValue]:
    """Values a recipient selector names.

    An absent key or an index past the end means the call names no recipient
    there. A node of the wrong shape (a string where the selector expects a
    list or an object) is not ignored: it yields one unparsed recipient, so a
    caller cannot hide a recipient from P-F by changing an argument's type.
    """
    node = arguments
    for seg in path:
        if isinstance(seg, int):
            if not isinstance(node, list):
                return [None]
            if seg >= len(node) or seg < -len(node):
                return []
            node = node[seg]
        else:
            if not isinstance(node, dict):
                return [None]
            if seg not in node:
                return []
            node = node[seg]
    return list(node) if isinstance(node, list) else [node]


def extract_recipients(sink: CompiledSink, arguments: JsonValue) -> tuple[str, ...]:
    """Sorted, de-duplicated recipients named by the call's recipient arguments.

    A value that is not a string, or a URL or address that cannot be read,
    yields :data:`UNPARSED_RECIPIENT`, which no reader set includes. So does
    a call to a sink with recipient arguments that names none of them: the
    upstream may fall back to a default recipient the policy cannot see.
    """
    found: set[str] = set()
    for selector in sink.recipients:
        for value in _values_at(arguments, selector.path):
            found.add(_extract_one(value, selector.extract))
    if sink.recipients and not found:
        return (UNPARSED_RECIPIENT,)
    return tuple(sorted(found))


# ---- checks -----------------------------------------------------------------------


def _inputs(request: PolicyRequest, control: ControlSource) -> list[tuple[str, Label]]:
    named = [(f"arg {a.path}", a.label) for a in _sorted_args(request.arg_labels)]
    named.append((control, request.control_label))
    return named


def _sorted_args(args: tuple[ArgLabel, ...]) -> list[ArgLabel]:
    return sorted(args, key=lambda a: a.path)


def check_trusted_action(
    sink: CompiledSink, request: PolicyRequest, control: ControlSource
) -> Decision:
    """P-T: consequential sinks need every input at or above the required integrity."""
    if not sink.consequential:
        return Decision(allowed=True, rule=RULE_PT)
    need = sink.required_integrity
    steps = tuple(
        FlowStep(source, label, f"integrity {label.integrity.wire} is below {need.wire}")
        for source, label in _inputs(request, control)
        if label.integrity < need
    )
    if steps:
        return Decision(False, RULE_PT, ErrorCode.DENIED_TRUSTED_ACTION, steps)
    return Decision(allowed=True, rule=RULE_PT)


def _open_world_ok(label: Label) -> bool:
    return label.readers.is_any and label.confidentiality == Confidentiality.PUBLIC


def _flow_reason(label: Label, recipients: tuple[str, ...]) -> str | None:
    missing = [r for r in recipients if not label.readable_by(r)]
    if not missing:
        return None
    return "readers exclude recipients: " + ", ".join(missing)


def check_permitted_flow(
    sink: CompiledSink, request: PolicyRequest, control: ControlSource
) -> Decision:
    """P-F: every input's readers include every recipient of the call."""
    recipients = tuple(sorted(set(request.recipients)))
    steps: list[FlowStep] = []
    for source, label in _inputs(request, control):
        if sink.open_world and not recipients:
            if not _open_world_ok(label):
                steps.append(FlowStep(source, label, "open-world sink needs public data"))
            continue
        reason = _flow_reason(label, recipients)
        if reason is not None:
            steps.append(FlowStep(source, label, reason))
    if steps:
        return Decision(False, RULE_PF, ErrorCode.DENIED_FLOW, tuple(steps))
    return Decision(allowed=True, rule=RULE_PF)


class Kernel:
    """P-T then P-F for one gateway mode.

    Bound: holds one :class:`SinkTable` (see its bound); no per-call state.
    """

    def __init__(self, mode: Literal["A", "B"], sinks: SinkTable | None = None) -> None:
        self.control: ControlSource = "pc" if mode == "A" else "context"
        self.sinks = sinks if sinks is not None else SinkTable()

    def check(self, request: PolicyRequest) -> Decision:
        sink = self.sinks.get(request.spec)
        trusted = check_trusted_action(sink, request, self.control)
        if not trusted.allowed:
            return trusted
        flow = check_permitted_flow(sink, request, self.control)
        if not flow.allowed:
            return flow
        return Decision(allowed=True, rule=RULE_KERNEL_OK)

    def recipients(self, spec: ToolSpec, arguments: JsonValue) -> tuple[str, ...]:
        return extract_recipients(self.sinks.get(spec), arguments)
