"""Where argument labels and the control label of a call come from.

Responsibility: two strategies behind one Protocol.

- Mode A (label-aware client, inside the TCB): argument labels are read from
  the request ``_meta`` in the fides-gateway convention, keyed
  ``$['arguments'][name]`` (an entry on ``$['arguments']`` or deeper inside
  the argument also counts); an argument with no entry gets the control label.
  The control label is ``pc`` from ``_meta[wire.PC_LABEL]``. A missing or
  malformed ``pc`` is taken as ``untrusted``, and a malformed label block
  labels every argument TOP, so a client that forgets to send labels is
  blocked rather than trusted. Results do not change any state. For
  recipient endorsement (ADR 0063) it also gives each argument the label
  the client sent for it, without the request root (see :func:`_own_label`).
- Mode B (label-unaware client): every argument and the control label are the
  context label, and every result label is joined into it.

It must not decide policy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from mcp_relay.types import ToolCall

from provgate import wire
from provgate.codecs.base import CodecError, LabelCodec
from provgate.gateway.contexts import ContextStore
from provgate.gateway.labeljson import parse_label
from provgate.jsonpath import Path, format_path, is_prefix
from provgate.labelmap import LabelMap
from provgate.labels import TOP, UNTRUSTED_PUBLIC, Label
from provgate.ports import ArgLabel

MISSING_PC = UNTRUSTED_PUBLIC
_ARGUMENTS: Path = ("arguments",)


@dataclass(frozen=True, slots=True)
class CallLabels:
    args: tuple[ArgLabel, ...]
    control: Label
    own: tuple[ArgLabel, ...] = ()
    """Mode A: each argument's own label, which recipient endorsement reads. Empty in mode B."""


class ControlLabels(Protocol):
    def labels_for(self, call: ToolCall) -> CallLabels: ...

    def observe(self, context_id: str, label: Label) -> None: ...


def _uniform(call: ToolCall, label: Label) -> tuple[ArgLabel, ...]:
    return tuple(ArgLabel(format_path((name,)), label) for name in sorted(call.arguments))


class ModeB:
    __slots__ = ("_contexts",)

    def __init__(self, contexts: ContextStore) -> None:
        self._contexts = contexts

    def labels_for(self, call: ToolCall) -> CallLabels:
        context = self._contexts.label(call.context_id)
        return CallLabels(_uniform(call, context), context)

    def observe(self, context_id: str, label: Label) -> None:
        self._contexts.observe(context_id, label)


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
        args = tuple(ArgLabel(format_path((n,)), _arg_label(decoded, n, pc)) for n in names)
        own = tuple(ArgLabel(format_path((n,)), _own_label(decoded, n, pc)) for n in names)
        return CallLabels(args, pc, own)

    def observe(self, context_id: str, label: Label) -> None:
        return None


def _pc(call: ToolCall) -> Label:
    raw = call.meta.get(wire.PC_LABEL)
    if raw is None:
        return MISSING_PC
    try:
        return parse_label(raw)
    except ValueError:
        return MISSING_PC


def _arg_label(decoded: LabelMap, name: str, pc: Label) -> Label:
    """Join of the root entry and the entries on, above or inside ``$['arguments'][name]``.

    The root (``$``) labels the whole request, so it bounds every argument from
    below: a client that labels the request untrusted cannot have an argument read
    as trusted. Without an entry for the argument itself, ``pc`` is joined in too.
    """
    root = [label for path, label in decoded.entries if not path]
    return Label.join_all([*root, *(_found(decoded, name) or [pc])])


def _own_label(decoded: LabelMap, name: str, pc: Label) -> Label:
    """Join of the entries on, above (below the root) or inside ``$['arguments'][name]``.

    The root is the client's summary of the whole request (in the fides-gateway
    convention at least the join of its parts), so it says nothing about which
    argument a value came from; the client is inside the TCB and its per-argument
    entries are what it knows. Without such an entry this is :func:`_arg_label`.
    """
    found = _found(decoded, name)
    return Label.join_all(found) if found else _arg_label(decoded, name, pc)


def _found(decoded: LabelMap, name: str) -> list[Label]:
    target: Path = (*_ARGUMENTS, name)
    return [
        label
        for path, label in decoded.entries
        if path and (is_prefix(path, target) or is_prefix(target, path))
    ]
