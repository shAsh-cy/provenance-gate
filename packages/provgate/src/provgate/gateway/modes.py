"""Where argument labels and the control label of a call come from.

Responsibility: two strategies behind one Protocol.

- Mode A (label-aware client, inside the TCB): argument labels are read from
  the request ``_meta`` in the fides-gateway convention, keyed
  ``$['arguments'][name]`` (an entry on ``$['arguments']`` or deeper inside
  the argument also counts); an argument with no entry gets the control label.
  The control label is ``pc`` from ``_meta[wire.PC_LABEL]``. A missing or
  malformed ``pc`` is taken as ``untrusted`` and a malformed label block
  labels every argument TOP (ADR 0021), so a client that sends no ``pc`` is
  blocked rather than trusted. A client that sends a ``pc`` but no label
  block gets that ``pc`` on every argument: the client is inside the TCB and
  an unlabelled argument defaults to the control label (ADR 0021). Results
  do not change any state. It also gives each argument the label the client
  sent for it, its effective label in the label map (see :func:`_own_label`),
  which joins the request root only into parts without an entry: recipient
  endorsement (ADR 0063) reads it, and so does P-F through
  :attr:`CallLabels.checked`. When the request carries ``_meta`` that is
  forwarded upstream (:func:`upstream_meta`) outside the MCP-reserved keys
  (:func:`labelled_meta`), its label is one more input of P-T and P-F, read the
  same way at ``$['_meta']`` (ADR 0063, Amended).
- Mode B (label-unaware client): every argument and the control label are the
  context label, and every result label is joined into it.

It must not decide policy.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Protocol

from mcp_relay.types import JsonObject, ToolCall

from provgate import wire
from provgate.codecs.base import CodecError, LabelCodec
from provgate.gateway.contexts import ContextStore
from provgate.gateway.labeljson import parse_label
from provgate.jsonpath import Path, format_path, is_prefix
from provgate.labelmap import LabelMap
from provgate.labels import ANY, TOP, UNTRUSTED_PUBLIC, Confidentiality, Integrity, Label
from provgate.ports import ArgLabel

MISSING_PC = UNTRUSTED_PUBLIC
_ARGUMENTS: Path = ("arguments",)
_META: Path = ("_meta",)
META_SOURCE = "_meta"
"""The path of the forwarded ``_meta`` among the labels decided on. It is not an
argument path (those start with ``$``), so no argument can share it."""
WHOLE_SOURCE = "$"
"""The path of a label on the request as a whole among the labels decided on: an input
that is no named argument, so P-T reads it whatever the roles (ADR 0076)."""
_GATEWAY_KEYS = (wire.FIDES_LABELS, wire.PROVGATE_CONFIDENTIALITY)


def upstream_meta(meta: JsonObject) -> JsonObject:
    """The request ``_meta`` without the gateway's own keys."""
    return {k: v for k, v in meta.items() if k not in _GATEWAY_KEYS and not k.startswith(wire.NS)}


def mcp_reserved(key: str) -> bool:
    """True for a ``_meta`` key under a prefix the MCP specification reserves.

    A prefix is the part before ``/``; it is reserved when one of its dot-separated
    labels is ``modelcontextprotocol`` or ``mcp``: the specification's forms
    (``modelcontextprotocol.io/``, ``tools.mcp.com/``) and the reverse-DNS form the
    SDK sends (``io.modelcontextprotocol/clientInfo``). The client SDK sets these
    keys for the protocol itself, on every request.
    """
    prefix, slash, _ = key.partition("/")
    labels = prefix.split(".") if slash else []
    return any(label in ("modelcontextprotocol", "mcp") for label in labels)


def labelled_meta(meta: JsonObject) -> JsonObject:
    """The forwarded ``_meta`` that can carry the client's data: without reserved keys."""
    return {k: v for k, v in upstream_meta(meta).items() if not mcp_reserved(k)}


@dataclass(frozen=True, slots=True)
class CallLabels:
    args: tuple[ArgLabel, ...]
    """Each argument's label joined with the request root (mode A) or the context label.
    The policy, the call hash and the decision record read :meth:`decided_on`."""
    control: Label
    own: tuple[ArgLabel, ...] = ()
    """Mode A: each argument's own label, which recipient endorsement reads. Empty in mode B."""
    checked: tuple[ArgLabel, ...] = ()
    """Mode A: the argument labels P-T and P-F decide on (see :func:`_checked`), and the
    label of the forwarded ``_meta`` under :data:`META_SOURCE` and of the request as a
    whole under :data:`WHOLE_SOURCE` when there are any. Empty in mode B, where they
    are :attr:`args`."""

    def decided_on(self) -> tuple[ArgLabel, ...]:
        """The argument labels the policy decides this call on."""
        return self.checked or self.args

    def by_argument(self) -> tuple[ArgLabel, ...]:
        """Mode A: the labels of single arguments (and of ``_meta``). Empty in mode B,
        where one label covers everything and says nothing about an argument."""
        return self.checked or self.own

    def carried(self) -> Label | None:
        """Mode A: the join of the call's argument labels, which bounds its result
        (the server may return what it was sent). None in mode B, where the context
        already holds every label, and for a call without arguments."""
        if not self.by_argument():
            return None
        # ``args`` are joined with the request's root label; ``checked`` adds ``_meta``.
        return Label.join_all(a.label for a in (*self.args, *self.checked))


CARRIED: ContextVar[Label | None] = ContextVar("provgate_carried", default=None)
"""What :meth:`CallLabels.carried` gave for the call being forwarded, from the policy
stage to the labelling stage of the same task."""


class ControlLabels(Protocol):
    def labels_for(self, call: ToolCall) -> CallLabels: ...

    async def observe(self, context_id: str, label: Label, oversized_by: str | None = None) -> None:
        """Record what a result says. The result may be handed out afterwards.
        ``oversized_by`` names its server when its label is TOP for too many readers."""
        ...


def _uniform(call: ToolCall, label: Label) -> tuple[ArgLabel, ...]:
    return tuple(ArgLabel(format_path((name,)), label) for name in sorted(call.arguments))


class ModeB:
    __slots__ = ("_contexts",)

    def __init__(self, contexts: ContextStore) -> None:
        self._contexts = contexts

    def labels_for(self, call: ToolCall) -> CallLabels:
        context = self._contexts.label(call.context_id)
        return CallLabels(_uniform(call, context), context)

    async def observe(self, context_id: str, label: Label, oversized_by: str | None = None) -> None:
        await self._contexts.record(context_id, label, oversized_by)


class ModeA:
    __slots__ = ("_codec",)

    def __init__(self, codec: LabelCodec) -> None:
        self._codec = codec

    def labels_for(self, call: ToolCall) -> CallLabels:
        pc = _pc(call)
        try:
            decoded = self._codec.decode(call.meta)
        except CodecError:
            top = _uniform(call, TOP)
            return CallLabels(top, pc.join(TOP), top)
        if decoded is None:
            uniform = _uniform(call, pc)
            return CallLabels(uniform, pc, uniform)
        names = sorted(call.arguments)
        args = tuple(ArgLabel(format_path((n,)), _arg_label(decoded, _at(n), pc)) for n in names)
        own = tuple(ArgLabel(format_path((n,)), _own_label(decoded, _at(n), pc)) for n in names)
        bound = _request_bound(call, decoded, pc)
        if _unnamed_secret(call, decoded, pc):
            own_checked = tuple(ArgLabel(o.path, _maybe_secret(o.label)) for o in own)
        else:
            own_checked = own
        checked = _checked(own_checked, bound) + _meta_checked(call, decoded, pc, bound)
        if names and bound < Integrity.TRUSTED_USER:
            checked = (ArgLabel(WHOLE_SOURCE, _floor(bound)), *checked)
        return CallLabels(args, pc, own, checked)

    async def observe(self, context_id: str, label: Label, oversized_by: str | None = None) -> None:
        return None


def _pc(call: ToolCall) -> Label:
    raw = call.meta.get(wire.PC_LABEL)
    if raw is None:
        return MISSING_PC
    try:
        return parse_label(raw)
    except ValueError:
        return MISSING_PC


def _at(name: str) -> Path:
    return (*_ARGUMENTS, name)


def _meta_checked(
    call: ToolCall, decoded: LabelMap, pc: Label, bound: Integrity
) -> tuple[ArgLabel, ...]:
    """The label P-T and P-F read for the forwarded ``_meta``, if it can carry data.

    The server receives that ``_meta`` with the arguments, so its data must not
    reach a recipient who may not read it. Keys under the prefixes MCP reserves
    (:func:`mcp_reserved`) are set by the client SDK on every request and carry
    protocol information, not data, so they alone add no input. It is read as an argument is:
    ``label_at($['_meta'])`` (the root when no entry lies on or inside it, then
    joined with ``pc``), with integrity lowered to ``bound``.
    """
    if not labelled_meta(call.meta):
        return ()
    return _checked((ArgLabel(META_SOURCE, _own_label(decoded, _META, pc)),), bound)


def _arg_label(decoded: LabelMap, target: Path, pc: Label) -> Label:
    """Join of the root entry and the entries on, above or inside ``target``.

    The root (``$``) labels the whole request, so it bounds every argument from
    below: a client that labels the request untrusted cannot have an argument read
    as trusted. Without an entry for the argument itself, ``pc`` is joined in too.
    """
    root = [label for path, label in decoded.entries if not path]
    return Label.join_all([*root, *(_found(decoded, target) or [pc])])


def _own_label(decoded: LabelMap, target: Path, pc: Label) -> Label:
    """The effective label of ``target``, an argument (:meth:`LabelMap.label_at`).

    That is the nearest entry at or above the argument, falling back to the root
    (``$``), joined with every entry inside it. An argument with its own entry (or
    one on ``$['arguments']``) is read without the root: the root is the client's
    summary of the whole request (in the fides-gateway convention at least the
    join of its parts), so it says nothing about which argument a value came
    from, and the client is inside the TCB. An argument with entries only inside
    it has unlabelled parts, which inherit the root, so the root is joined in as
    ``label_at`` does. Without any entry for the argument this is
    :func:`_arg_label`, the root joined with ``pc`` (ADR 0021).
    """
    if not _found(decoded, target):
        return _arg_label(decoded, target, pc)
    return decoded.label_at(target)


def _request_bound(call: ToolCall, decoded: LabelMap, pc: Label) -> Integrity:
    """The integrity a label on the request as a whole asks of every argument.

    The root (``$``) of the reference runtime is the join of the argument labels,
    so an untrusted ``body`` makes it untrusted. That says nothing about ``to``,
    and it must not refuse a call whose only untrusted argument is content
    (ADR 0076). So a root whose integrity is accounted for by ``pc`` or by an
    explicit entry on or inside an input of the call (an argument, or a ``_meta``
    that P-T reads) sets no bound: that input is judged by its own role. A root
    lower than all of them says that something in the request is untrusted
    without saying what, so it bounds every argument and is an input of its own.
    An argument without an entry accounts for nothing. An entry on
    ``$['arguments']`` labels the whole argument object and always bounds.
    """
    parts, whole = _parts_and_whole(call, decoded, pc)
    found = [label.integrity for label in whole]
    if decoded.root.integrity < min(label.integrity for label in parts):
        found.append(decoded.root.integrity)
    return min(found, default=Integrity.TRUSTED_USER)


def _parts_and_whole(
    call: ToolCall, decoded: LabelMap, pc: Label
) -> tuple[list[Label], list[Label]]:
    """The labels that account for the root (``pc`` and the entries on or inside an input of
    the call), and those on the whole argument object, which always bound."""
    has_meta = bool(labelled_meta(call.meta))
    parts, whole = [pc], []
    for path, label in decoded.entries:
        argument = len(path) > 1 and path[:1] == _ARGUMENTS and path[1] in call.arguments
        if argument or (has_meta and path[:1] == _META):
            parts.append(label)
        elif path == _ARGUMENTS:
            whole.append(label)
    return parts, whole


def _unnamed_secret(call: ToolCall, decoded: LabelMap, pc: Label) -> bool:
    """Whether the request says it holds a secret without saying where: its root is
    ``secret`` and no input is, or the whole argument object is labelled ``secret``.

    The reference runtime never sends this, because its root is the join of the inputs.
    A root that an input accounts for says nothing about the other arguments.
    """
    parts, whole = _parts_and_whole(call, decoded, pc)
    if any(label.confidentiality == Confidentiality.SECRET for label in whole):
        return True
    named = any(label.confidentiality == Confidentiality.SECRET for label in parts)
    return decoded.root.confidentiality == Confidentiality.SECRET and not named


def _maybe_secret(label: Label) -> Label:
    """An untrusted input of a request with an unnamed secret is read as that secret, so
    P-T does not skip it when it is content (ADR 0076). Other inputs keep their label."""
    if label.integrity != Integrity.UNTRUSTED:
        return label
    return replace(label, confidentiality=Confidentiality.SECRET)


def _floor(bound: Integrity) -> Label:
    """A label that carries only integrity: joining it changes nothing else."""
    return Label(bound, Confidentiality.PUBLIC, ANY)


def _checked(own: tuple[ArgLabel, ...], bound: Integrity) -> tuple[ArgLabel, ...]:
    """Each input's own label with its integrity lowered to ``bound``.

    ``bound`` comes from a label on the request as a whole (:func:`_request_bound`):
    a client that labels the request untrusted cannot have an argument read as
    trusted. P-F reads confidentiality and readers, which come from the
    argument's own label only. The root is the join of every argument
    (``request_meta``), so taking its confidentiality would make each argument
    as secret as the most secret one and its readers as narrow as the narrowest,
    and the gateway would deny flows the runtime's pre-check allows (ADR 0063,
    Amended). An argument without an entry on or above it already has the root
    joined in.
    """
    floor = _floor(bound)
    return tuple(ArgLabel(o.path, o.label.join(floor)) for o in own)


def _found(decoded: LabelMap, target: Path) -> list[Label]:
    return [
        label
        for path, label in decoded.entries
        if path and (is_prefix(path, target) or is_prefix(target, path))
    ]
