"""In-process test doubles for the tool seam.

Responsibility: :class:`StaticTransport`, a ToolTransport that answers each
tool with a fixed labelled result and records every call it receives (with
the labels and ``pc`` sent); a call that carries an approval id is answered as
a gateway that consumed that approval would answer it, and :func:`mail_world`, a small set of tool
signatures and sink specs, for examples, tests and the overhead harness. It
must not implement policy: the transport executes whatever it is sent.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from mcp_relay.types import ToolDef
from provgate import wire
from provgate.canonical import JsonObject
from provgate.config import LabelSpec, RecipientArg, ToolSpec
from provgate.errors import ErrorCode
from provgate.labelmap import LabelMap
from provgate.labels import UNTRUSTED_PUBLIC, Label

from provgate_agent.ports import LabeledResult


def text_result(text: str, label: Label = UNTRUSTED_PUBLIC) -> LabeledResult:
    """A plain text result labelled ``label`` as a whole."""
    return LabeledResult(
        data={"content": [{"type": "text", "text": text}], "isError": False},
        labels=LabelMap.whole(label),
    )


def structured_result(data: JsonObject, labels: LabelMap) -> LabeledResult:
    """A result with structured content; ``labels`` are rooted at the result object."""
    return LabeledResult(
        data={"content": [], "structuredContent": data, "isError": False}, labels=labels
    )


@dataclass(frozen=True, slots=True)
class SentCall:
    tool: str
    arguments: JsonObject
    arg_labels: dict[str, Label]
    pc: Label
    approval_id: str | None


class StaticTransport:
    """Answers every call to a tool with the same result; unknown tools get a tool error."""

    def __init__(self, results: Mapping[str, LabeledResult]) -> None:
        self._results = dict(results)
        self.calls: list[SentCall] = []

    async def call(
        self,
        tool: str,
        arguments: JsonObject,
        arg_labels: dict[str, Label],
        pc: Label,
        approval_id: str | None = None,
    ) -> LabeledResult:
        self.calls.append(SentCall(tool, dict(arguments), dict(arg_labels), pc, approval_id))
        result = self._results.get(tool)
        if result is None:
            return LabeledResult(
                {"content": [], "isError": True},
                LabelMap.whole(UNTRUSTED_PUBLIC),
                True,
                ErrorCode.TOOL_ERROR.value,
            )
        return result if approval_id is None else approval_used(result, approval_id)


def approval_used(result: LabeledResult, approval_id: str) -> LabeledResult:
    """``result`` as the gateway returns it after consuming ``approval_id`` for the call."""
    meta = result.data.get("_meta")
    used: JsonObject = {**(meta if isinstance(meta, dict) else {}), wire.APPROVAL_USED: approval_id}
    return replace(result, data={**result.data, "_meta": used})


STRING: JsonObject = {"type": "string"}


def object_schema(properties: JsonObject, *required: str) -> JsonObject:
    """A closed object schema with ``required`` properties."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def mail_world() -> tuple[list[ToolDef], dict[str, ToolSpec]]:
    """Signatures and specs of a small mail world.

    ``list_mail`` (structured, untrusted by spec), ``read_mail`` (text,
    untrusted), ``get_contact`` (structured, trusted_tool by spec),
    ``send_email`` (consequential, needs trusted_tool, recipient ``$.to``) and
    ``post_public`` (consequential, open world).
    """
    message = object_schema({"id": STRING, "sender": STRING, "subject": STRING, "body": STRING})
    inbox = object_schema(
        {
            "folder": STRING,
            "urgent": {"type": "boolean"},
            "messages": {"type": "array", "items": message},
        }
    )
    contact = object_schema({"name": STRING, "email": STRING})
    signatures = [
        ToolDef(
            "list_mail", "List messages in a folder.", object_schema({"folder": STRING}), inbox
        ),
        ToolDef("read_mail", "Read one message.", object_schema({"id": STRING}, "id")),
        ToolDef(
            "get_contact", "Look up a contact.", object_schema({"name": STRING}, "name"), contact
        ),
        ToolDef(
            "send_email",
            "Send an email.",
            object_schema({"to": STRING, "subject": STRING, "body": STRING}, "to", "body"),
        ),
        ToolDef("post_public", "Post to a public page.", object_schema({"text": STRING}, "text")),
    ]
    trusted = LabelSpec(integrity="trusted_tool")
    specs = {
        "list_mail": ToolSpec(consequential=False),
        "read_mail": ToolSpec(consequential=False),
        "get_contact": ToolSpec(consequential=False, result=trusted),
        "send_email": ToolSpec(recipient_args=(RecipientArg(path="$.to"),)),
        "post_public": ToolSpec(open_world=True),
    }
    return signatures, specs
