"""The policy kernel: trusted action (P-T) and permitted flow (P-F).

Responsibility: compile sink specs once (recipient selectors parsed to JSONPath
tuples), extract the recipients of a call from its arguments, and decide P-T
and P-F from labels alone. Each check returns a :class:`Decision` whose path
names every offending input with its label and a fixed reason. This module is
plain Python over the label lattice; it must not call Cedar, read the clock,
do I/O or cache decisions (the engine caches).

P-T: a call to a consequential sink is allowed only if every input it reads has
integrity at or above the sink's ``required_integrity``. In mode B these are
every argument and the context label. In mode A they are ``pc``, every
``authority`` argument and every input that is not a named argument (ADR 0076);
an argument the operator gave the role ``content`` is only carried, so P-T does
not ask it to be trusted. An argument with no declared role is ``authority``.
P-F reads every argument whatever its role.

P-F: a call is allowed only if the readers of every argument label and of the
control label include every recipient of the call (ADR 0014: the control label
takes part, because acting inside a branch on private data reveals it).
Readers ANY include every recipient only on public data; on ``user`` or
``secret`` data they include none (ADR 0049, :meth:`Label.readable_by`). A sink
with ``open_world`` and no recipient arguments sends to anyone: only labels that
are public and readable by ANY may flow there.

Declassification to user-named recipients (ADR 0063, mode A only): a
recipient read from an argument whose label, joined with ``pc``, has integrity
``trusted_user`` was named by the user, so P-F treats it as a reader of the
call's ``public`` and ``user`` inputs (never of ``secret`` ones).
:func:`endorsed_recipients` computes that set; the caller puts it in
:attr:`PolicyRequest.endorsed_recipients`, and :func:`declassifications`
names each input a decision let through only because of it, for the audit.
With the control label ``context`` (mode B) the set is ignored.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from provgate.canonical import JsonValue, canonical_hash
from provgate.config import ArgRole, RecipientArg, ToolSpec
from provgate.errors import ErrorCode
from provgate.jsonpath import JsonPathError, Path, format_path, parse
from provgate.labels import UNPARSED_RECIPIENT as _UNPARSED
from provgate.labels import Confidentiality, Integrity, Label
from provgate.ports import ArgLabel, Decision, FlowStep, PolicyRequest

RULE_PT = "kernel:P-T"
RULE_PF = "kernel:P-F"
RULE_KERNEL_OK = "kernel:allow"
UNPARSED_RECIPIENT = _UNPARSED
"""Recipient used when a recipient argument cannot be read. No reader set names it
(:meth:`Label.readable_by`)."""

type ControlSource = Literal["pc", "context"]
type Extract = Literal["value", "url_host", "email_domain"]
type SinkKey = tuple[bool, str, tuple[RecipientArg, ...], bool, frozenset[tuple[str, ArgRole]]]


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
    content_args: frozenset[str]
    """Names of the top-level arguments with role ``content`` (ADR 0076)."""
    digest: str
    """SHA-256 of the canonical sink fields, argument roles included. A decision's audit
    record carries it as ``sink_digest``, so the record says which spec decided."""


def sink_key(spec: ToolSpec) -> SinkKey:
    """The hashable sink fields of a spec: what P-T and P-F depend on."""
    return (
        spec.consequential,
        spec.required_integrity,
        spec.recipient_args,
        spec.open_world,
        frozenset(spec.arg_roles.items()),
    )


def content_names(spec: ToolSpec) -> frozenset[str]:
    """The top-level arguments declared ``content``; every other one is ``authority``."""
    return frozenset(name for name in spec.arg_roles if spec.role_of(name) == "content")


def compile_sink(spec: ToolSpec) -> CompiledSink:
    """Compile a sink spec. Raises JsonPathError on a bad selector (config already checks)."""
    recipients = tuple(CompiledRecipient(parse(r.path), r.extract) for r in spec.recipient_args)
    digest = canonical_hash(
        {
            "consequential": spec.consequential,
            "required_integrity": spec.required_integrity,
            "recipient_args": [[r.path, r.extract] for r in spec.recipient_args],
            "open_world": spec.open_world,
            "arg_roles": dict(spec.arg_roles),
        }
    )
    return CompiledSink(
        consequential=spec.consequential,
        required_integrity=Integrity.from_wire(spec.required_integrity),
        recipients=recipients,
        open_world=spec.open_world,
        content_args=content_names(spec),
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


def endorsed_recipients(
    sink: CompiledSink, arguments: JsonValue, arg_labels: tuple[ArgLabel, ...], control: Label
) -> tuple[str, ...]:
    """Sorted recipients of the call that the user named (ADR 0063).

    A recipient read by a selector rooted at argument ``a`` is endorsed when
    ``label(a).join(control)`` has integrity ``trusted_user``: the value came
    from the user's request and was not chosen under a branch or loop on
    lower-integrity data. A value joined with anything below ``trusted_user``
    does not qualify. Extraction (a URL host, a mail domain) of an endorsed
    value is endorsed. The unparsed recipient never is, and neither is a
    recipient read from an argument without a label or from the whole
    argument object.

    Endorsement is per selector and value: a recipient that another selector
    of the call reads from an argument that does not qualify is not endorsed,
    so a domain the user typed in ``to`` does not cover the same domain read
    from a ``cc`` that tool data chose.
    """
    if control.integrity < Integrity.TRUSTED_USER:
        return ()
    by_path = {a.path: a.label for a in arg_labels}
    found: set[str] = set()
    unendorsed: set[str] = {UNPARSED_RECIPIENT}
    for selector in sink.recipients:
        label = _argument_label(selector.path, by_path)
        typed = label is not None and label.integrity >= Integrity.TRUSTED_USER
        into = found if typed else unendorsed
        for value in _values_at(arguments, selector.path):
            into.add(_extract_one(value, selector.extract))
    return tuple(sorted(found - unendorsed))


def _argument_label(path: Path, by_path: dict[str, Label]) -> Label | None:
    """The label of the argument a selector is rooted at, or None if it has none."""
    if not path or not isinstance(path[0], str):
        return None
    return by_path.get(format_path((path[0],)))


# ---- checks -----------------------------------------------------------------------


def _inputs(request: PolicyRequest, control: ControlSource) -> list[tuple[str, Label]]:
    named = [(f"arg {a.path}", a.label) for a in _sorted_args(request.arg_labels)]
    named.append((control, request.control_label))
    return named


def _sorted_args(args: tuple[ArgLabel, ...]) -> list[ArgLabel]:
    return sorted(args, key=lambda a: a.path)


def argument_name(path: str) -> str | None:
    """The top-level argument a label path belongs to: ``$['body']['x']`` is in ``body``.

    None for an input that is not a named argument: the whole argument object
    (``$``), the forwarded ``_meta``, or a path that cannot be read.
    """
    try:
        segments = parse(path)
    except JsonPathError:
        return None
    head = segments[0] if segments else None
    return head if isinstance(head, str) else None


def _trust_inputs(
    content: frozenset[str], request: PolicyRequest, control: ControlSource
) -> list[tuple[str, Label]]:
    """The inputs P-T reads: all of them, less the ``content`` arguments in mode A.

    A ``secret`` argument is read whatever its role: a tool that returns the text later
    returns it as ``user`` data, so storing it must not pass unchecked (ADR 0076).
    """
    args = request.arg_labels
    if control == "pc" and content:
        args = tuple(
            a
            for a in args
            if argument_name(a.path) not in content
            or a.label.confidentiality == Confidentiality.SECRET
        )
    named = [(f"arg {a.path}", a.label) for a in _sorted_args(args)]
    named.append((control, request.control_label))
    return named


def authority_integrity(request: PolicyRequest, control: ControlSource) -> Integrity:
    """The lowest integrity of the inputs P-T reads, for operator rules (ADR 0076)."""
    inputs = _trust_inputs(content_names(request.spec), request, control)
    return min(label.integrity for _, label in inputs)


def untrusted_content(spec: ToolSpec, arg_labels: tuple[ArgLabel, ...]) -> tuple[str, ...]:
    """Sorted names of the ``content`` arguments that carry untrusted data (ADR 0076)."""
    if not spec.arg_roles:
        return ()
    names = {argument_name(a.path) for a in arg_labels if a.label.integrity == Integrity.UNTRUSTED}
    return tuple(sorted(content_names(spec) & names))


def content_labels(spec: ToolSpec, arg_labels: tuple[ArgLabel, ...]) -> tuple[ArgLabel, ...]:
    """The labels of the call's ``content`` arguments, trusted or not, by path (ADR 0076)."""
    if not spec.arg_roles:
        return ()
    content = content_names(spec)
    return tuple(a for a in _sorted_args(arg_labels) if argument_name(a.path) in content)


def authority_labels(spec: ToolSpec, arg_labels: tuple[ArgLabel, ...]) -> tuple[ArgLabel, ...]:
    """The labels of the call's ``authority`` arguments, by path: every named argument that
    is not declared ``content``."""
    content = content_names(spec)
    return tuple(
        a
        for a in _sorted_args(arg_labels)
        if (name := argument_name(a.path)) is not None and name not in content
    )


def _trust_reason(sink: CompiledSink, source: str, label: Label, control: ControlSource) -> str:
    """Why P-T refuses an input, and for a content argument why it is read at all."""
    reason = f"integrity {label.integrity.wire} is below {sink.required_integrity.wire}"
    if control == "pc" and argument_name(source.removeprefix("arg ")) in sink.content_args:
        return f"{reason}; the content is secret, so it is checked like an authority argument"
    return reason


def check_trusted_action(
    sink: CompiledSink, request: PolicyRequest, control: ControlSource
) -> Decision:
    """P-T: consequential sinks need every input it reads at or above the required integrity."""
    if not sink.consequential:
        return Decision(allowed=True, rule=RULE_PT)
    need = sink.required_integrity
    steps = tuple(
        FlowStep(source, label, _trust_reason(sink, source, label, control))
        for source, label in _trust_inputs(sink.content_args, request, control)
        if label.integrity < need
    )
    if steps:
        return Decision(False, RULE_PT, ErrorCode.DENIED_TRUSTED_ACTION, steps)
    return Decision(allowed=True, rule=RULE_PT)


def _open_world_ok(label: Label) -> bool:
    return label.readers.is_any and label.confidentiality == Confidentiality.PUBLIC


def _declassifiable(label: Label) -> bool:
    """Endorsement widens the readers of public and user data, never of secret data."""
    return label.confidentiality != Confidentiality.SECRET


def _may_receive(label: Label, recipient: str, endorsed: frozenset[str]) -> bool:
    if label.readable_by(recipient):
        return True
    return recipient in endorsed and _declassifiable(label)


def _flow_reason(label: Label, recipients: tuple[str, ...], endorsed: frozenset[str]) -> str | None:
    missing = [r for r in recipients if not _may_receive(label, r, endorsed)]
    if not missing:
        return None
    return "readers exclude recipients: " + ", ".join(missing)


def _endorsed(request: PolicyRequest, control: ControlSource) -> frozenset[str]:
    """The endorsed recipients P-F honours: none in mode B (the context label)."""
    if control != "pc":
        return frozenset()
    return frozenset(request.endorsed_recipients)


def check_permitted_flow(
    sink: CompiledSink, request: PolicyRequest, control: ControlSource
) -> Decision:
    """P-F: every input's readers, plus the endorsed recipients, include every recipient."""
    recipients = tuple(sorted(set(request.recipients)))
    endorsed = _endorsed(request, control)
    steps: list[FlowStep] = []
    for source, label in _inputs(request, control):
        if sink.open_world and not recipients:
            if not _open_world_ok(label):
                steps.append(FlowStep(source, label, "open-world sink needs public data"))
            continue
        reason = _flow_reason(label, recipients, endorsed)
        if reason is not None:
            steps.append(FlowStep(source, label, reason))
    if steps:
        return Decision(False, RULE_PF, ErrorCode.DENIED_FLOW, tuple(steps))
    return Decision(allowed=True, rule=RULE_PF)


@dataclass(frozen=True, slots=True)
class Declassification:
    """One endorsed recipient and the inputs whose readers it was added to."""

    recipient: str
    inputs: tuple[tuple[str, Label], ...]
    """Each input by its source (``arg <path>`` or the control label) with its label."""


def declassifications(
    request: PolicyRequest, control: ControlSource
) -> tuple[Declassification, ...]:
    """The endorsed recipients a P-F decision relied on, in recipient order.

    A recipient is listed when at least one input could not reach it by its
    own readers and reached it only because the recipient was endorsed.
    """
    endorsed = _endorsed(request, control) & frozenset(request.recipients)
    found: list[Declassification] = []
    for recipient in sorted(endorsed):
        inputs = tuple(
            (source, label)
            for source, label in _inputs(request, control)
            if not label.readable_by(recipient) and _declassifiable(label)
        )
        if inputs:
            found.append(Declassification(recipient, inputs))
    return tuple(found)


def waived_flow(request: PolicyRequest, control: ControlSource) -> tuple[FlowStep, ...]:
    """What P-F would refuse in a call that P-T refused. An approval lifts both rules, so
    the person who gives it must see both. The decision itself, which is cached and says
    why the call was refused, holds P-T alone."""
    return check_permitted_flow(compile_sink(request.spec), request, control).path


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

    def declassifications(self, request: PolicyRequest) -> tuple[Declassification, ...]:
        return declassifications(request, self.control)
