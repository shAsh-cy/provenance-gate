"""The redaction and labelling stages of the interceptor chain.

Responsibility:

- ``RedactionStage`` (innermost, next to the upstream): replace every known
  secret value in the raw result, including values split across adjacent
  text blocks, and pass the redacted paths to the labelling stage under an
  internal ``_meta`` key (any upstream-supplied copy of that key is removed
  beforehand; it can only add restrictions anyway).
- ``LabellingStage``: compute the gateway's own label map with the tool's
  labeler, combine it with upstream labels (restrict only, unless the tool is
  pinned and its server has ``trust_labels``), restrict it in mode A with the
  labels of the call's arguments, which the server may return, label redacted paths
  ``secret``, lower everything to ``untrusted`` if the tool is not pinned,
  replace upstream label keys in ``_meta`` with our encodings (fides-gateway
  convention and Agent Framework ``ifc``), join the result into the mode B
  context and publish a ``label`` event.

The label map of one result lives only in local variables of one call
(bound: one per in-flight request; dropped when the response is returned).
Neither stage may decide policy.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace

from mcp_relay.interceptor import CallNext
from mcp_relay.types import JsonObject, JsonValue, ToolCall, ToolDef, ToolResult

from provgate import wire
from provgate.codecs.agent_framework import IFC_KEY
from provgate.codecs.base import LabelCodec
from provgate.codecs.sep1913 import META_KEY as SEP_META_KEY
from provgate.gateway.modes import CARRIED, ControlLabels
from provgate.gateway.readerbound import OVERSIZED, bounded_map
from provgate.gateway.recorder import Recorder
from provgate.gateway.upstream_labels import UpstreamLabels, strip_keys
from provgate.jsonpath import JsonPathError, format_path, parse
from provgate.labelers.base import UNTRUSTED_CAP, PinView, label_map
from provgate.labelers.registry import LabelerRegistry
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, TOP, Confidentiality, Integrity, Label
from provgate.secrets.redactor import Redactor

_log = logging.getLogger(__name__)

REDACTED_PATHS = f"{wire.NS}/redacted-paths"
"""Internal: set by the redaction stage, removed by the labelling stage."""
SECRET = Label(Integrity.TRUSTED_USER, Confidentiality.SECRET)
"""Joined into a redacted path: raises confidentiality only."""
INTERPRETED_KEYS = frozenset({wire.FIDES_LABELS, IFC_KEY, SEP_META_KEY})


class RedactionStage:
    __slots__ = ("_redactor",)

    def __init__(self, redactor: Redactor) -> None:
        self._redactor = redactor

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return list(tools)

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        raw = await call_next(call)
        if REDACTED_PATHS in raw.meta:
            raw = replace(raw, meta={k: v for k, v in raw.meta.items() if k != REDACTED_PATHS})
        redaction = self._redactor.redact_result(raw)
        if not redaction.paths:
            return redaction.result
        paths: list[JsonValue] = [format_path(p) for p in redaction.paths]
        return redaction.result.with_meta({REDACTED_PATHS: paths})


def _secret_map(meta: JsonObject) -> LabelMap | None:
    raw = meta.get(REDACTED_PATHS)
    if not isinstance(raw, list):
        return None
    entries = {}
    for item in raw:
        if not isinstance(item, str):
            return LabelMap.whole(SECRET)
        try:
            entries[parse(item)] = SECRET
        except JsonPathError:
            return LabelMap.whole(SECRET)
    return label_map(SECRET if () in entries else BOTTOM, entries)


class LabellingStage:
    __slots__ = (
        "_control",
        "_encoders",
        "_pins",
        "_recorder",
        "_registry",
        "_trusting",
        "_upstream",
        "_warned",
    )

    def __init__(
        self,
        *,
        registry: LabelerRegistry,
        pins: PinView,
        trusting_servers: frozenset[str],
        upstream: UpstreamLabels,
        encoders: Sequence[LabelCodec],
        control: ControlLabels,
        recorder: Recorder,
    ) -> None:
        self._registry = registry
        self._pins = pins
        self._trusting = trusting_servers
        self._upstream = upstream
        self._encoders = tuple(encoders)
        self._control = control
        self._recorder = recorder
        self._warned: set[str] = set()
        """Servers whose readers were too many. One entry per configured server at most."""

    def on_list_tools(self, server_id: str, tools: Sequence[ToolDef]) -> list[ToolDef]:
        return list(tools)

    async def on_call(self, call: ToolCall, call_next: CallNext) -> ToolResult:
        raw = await call_next(call)
        labels = self.label(call, raw)
        meta = strip_keys(raw.meta, INTERPRETED_KEYS, wire.NS)
        for encoder in self._encoders:
            meta.update(encoder.encode(labels))
        whole = labels.whole_label()
        oversized_by = call.server_id if whole == TOP and self._oversized(call, raw) else None
        await self._control.observe(call.context_id, whole, oversized_by)
        self._recorder.labelled(call.context_id, call.server_id, call.tool, labels)
        return replace(raw, meta=meta)

    def _oversized(self, call: ToolCall, raw: ToolResult) -> bool:
        """Whether a label of ``raw`` became TOP because it names too many readers. It
        labels ``raw`` again, which only a result whose label is TOP pays for."""
        compiled = self._registry.lookup(call.server_id, call.tool)
        own = compiled.labeler.label(call, raw, compiled.spec)
        found = bounded_map(own) is not own or self._upstream.oversized(raw)
        if found and call.server_id not in self._warned:
            self._warned.add(call.server_id)
            _log.warning(
                "server %s: %s, so the result counts as untrusted and secret; further ones of "
                "this server are not logged",
                call.server_id,
                OVERSIZED,
            )
        return found

    def label(self, call: ToolCall, raw: ToolResult) -> LabelMap:
        """The final label map of ``raw`` (redacted already) for ``call``."""
        compiled = self._registry.lookup(call.server_id, call.tool)
        own = compiled.labeler.label(call, raw, compiled.spec)
        pinned = self._pins.tool_pinned(call.server_id, call.tool)
        if pinned and call.server_id in self._trusting:
            labels = self._upstream.trusting(own, raw)
        else:
            labels = self._upstream.restrict(own, raw)
        carried = CARRIED.get()
        if carried is not None:
            labels = labels.restrict(LabelMap.whole(carried))
        secrets = _secret_map(raw.meta)
        if secrets is not None:
            labels = labels.restrict(secrets)
        return bounded_map(labels if pinned else labels.restrict(UNTRUSTED_CAP))
