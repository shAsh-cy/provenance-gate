"""Mode A tool transport over an MCP client connected to the gateway.

Responsibility: implement :class:`~provgate_agent.ports.ToolTransport` with an
``mcp.Client``. Each ``tools/call`` carries, in the params ``_meta``: argument
labels in the fides-gateway convention under ``wire.FIDES_LABELS``, keyed
``$['arguments']['<name>']`` (encoded by :class:`FidesCodec`, so the exact
confidentiality travels in our extension key); the interpreter's ``pc`` under
``wire.PC_LABEL`` as ``{"integrity", "confidentiality", "readers"}`` with
readers null for ANY; and ``wire.APPROVAL_ID`` when the call was approved.
Result labels are decoded with :class:`FidesCodec`; a result without labels is
treated as untrusted and public, and a malformed label block as the top of the
lattice. Denials keep the gateway's ``wire.ERROR_CODE`` in ``error_code``;
:func:`provgate_agent.outcomes.classify` turns them into typed outcomes. This
module must not decide policy and must not drop or relax a label.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import mcp_types as types
from mcp import Client
from provgate import wire
from provgate.canonical import JsonObject, JsonValue
from provgate.codecs.base import CodecError
from provgate.codecs.fides import FidesCodec
from provgate.jsonpath import format_path
from provgate.labelmap import LabelMap
from provgate.labels import BOTTOM, TOP, UNTRUSTED_PUBLIC, Label

from provgate_agent.ports import LabeledResult
from provgate_agent.values import label_json


def argument_path(name: str) -> str:
    return format_path(("arguments", name))


def request_meta(
    codec: FidesCodec, arg_labels: Mapping[str, Label], pc: Label, approval_id: str | None
) -> JsonObject:
    """The ``_meta`` of a mode A ``tools/call``."""
    items = {argument_path(name): label for name, label in arg_labels.items()}
    labels = LabelMap.from_strings(items, Label.join_all(arg_labels.values()) if items else BOTTOM)
    meta: JsonObject = dict(codec.encode(labels))
    meta[wire.PC_LABEL] = label_json(pc)
    if approval_id is not None:
        meta[wire.APPROVAL_ID] = approval_id
    return meta


def decode_result(codec: FidesCodec, data: JsonObject) -> LabeledResult:
    meta = data.get("_meta")
    meta_obj: JsonObject = meta if isinstance(meta, dict) else {}
    try:
        labels = codec.decode(meta_obj) or LabelMap.whole(UNTRUSTED_PUBLIC)
    except CodecError:
        labels = LabelMap.whole(TOP)
    code = meta_obj.get(wire.ERROR_CODE)
    return LabeledResult(
        data=data,
        labels=labels,
        is_error=data.get("isError") is True,
        error_code=code if isinstance(code, str) else None,
    )


class GatewayToolClient:
    """A ToolTransport that sends labels to the gateway over an open MCP client."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self._codec = FidesCodec()

    async def call(
        self,
        tool: str,
        arguments: JsonObject,
        arg_labels: dict[str, Label],
        pc: Label,
        approval_id: str | None = None,
    ) -> LabeledResult:
        meta = request_meta(self._codec, arg_labels, pc, approval_id)
        result = await self._client.call_tool(
            tool, dict(arguments), meta=cast(types.RequestParamsMeta, meta)
        )
        return decode_result(self._codec, wire_result(result))


def wire_result(result: types.CallToolResult) -> JsonObject:
    """The result as a JSON object in MCP wire shape (label paths are rooted here)."""
    dumped: JsonValue = result.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert isinstance(dumped, dict)
    dumped.setdefault("isError", False)
    return dumped
