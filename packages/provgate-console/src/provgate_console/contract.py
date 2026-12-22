"""What the console accepts from the gateway.

Responsibility: parse gateway JSON and check it against the parts of the
contract the console and the web app rely on (``schemas/events.schema.json``
version 1 and the approval in ``schemas/console.schema.json``). A test holds
the field tables equal to the required fields of those schemas. Accepted
events are forwarded with the same content; anything else is refused with a
fixed text. An event type that is not the gateway's (``link`` above all) must
never pass, because the console speaks for itself in ``link`` events.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import NoReturn

from provgate_console.errors import GatewayAnswerError

type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None
type JsonObject = dict[str, JsonValue]

EVENTS_SCHEMA_VERSION = 1
MODES = ("A", "B")

EVENT_COMMON: Mapping[str, str] = {"type": "string", "ts": "number", "seq": "integer"}
EVENT_FIELDS: Mapping[str, Mapping[str, str]] = {
    "hello": {"gateway_version": "string", "schema_version": "integer", "mode": "string"},
    "decision": {
        "decision_id": "string",
        "context_id": "string",
        "server": "string",
        "tool": "string",
        "allowed": "boolean",
        "rule": "string",
    },
    "label": {"context_id": "string", "server": "string", "tool": "string", "whole": "object"},
    "approval_requested": {
        "approval_id": "string",
        "call_hash": "string",
        "context_id": "string",
        "server": "string",
        "tool": "string",
        "rule": "string",
        "expires_at": "number",
    },
    "approval_resolved": {"approval_id": "string", "status": "string"},
    "context_reset": {"context_id": "string"},
    "heartbeat": {},
}
APPROVAL_FIELDS: Mapping[str, str] = {
    "approval_id": "string",
    "call_hash": "string",
    "context_id": "string",
    "server": "string",
    "tool": "string",
    "arguments": "object",
    "rule": "string",
    "path": "array",
    "created_at": "number",
    "expires_at": "number",
    "status": "string",
    "batched": "integer",
}
_PYTHON_TYPES: Mapping[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
}


def dump(value: JsonValue) -> str:
    """One line of ASCII JSON, in the gateway's own compact form."""
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def parse_object(data: bytes) -> JsonObject:
    try:
        value = json.loads(data, parse_constant=_refuse_constant)
        dump(value)  # a number too large for JSON is found here, not in a browser
    except (ValueError, RecursionError):
        raise GatewayAnswerError("the gateway sent invalid JSON") from None
    if not isinstance(value, dict):
        raise GatewayAnswerError("the gateway sent JSON that is not an object")
    return value


def _refuse_constant(_: str) -> NoReturn:
    raise ValueError("not JSON")


def check_event(event: JsonObject) -> str:
    """The event's type, when it is a gateway event of schema version 1."""
    kind = event.get("type")
    fields = EVENT_FIELDS.get(kind) if isinstance(kind, str) else None
    if fields is None:
        raise GatewayAnswerError("the gateway sent an event of an unknown type")
    _check_fields(event, {**EVENT_COMMON, **fields})
    if kind == "hello" and event["mode"] not in MODES:
        raise GatewayAnswerError("the gateway named an unknown mode")
    return str(kind)


def check_approval(approval: JsonValue) -> JsonObject:
    if not isinstance(approval, dict):
        raise GatewayAnswerError("the gateway sent an approval that is not an object")
    _check_fields(approval, APPROVAL_FIELDS)
    return approval


def check_approvals(answer: JsonObject) -> JsonObject:
    items = answer.get("approvals")
    if not isinstance(items, list):
        raise GatewayAnswerError("the gateway sent no list of approvals")
    for item in items:
        check_approval(item)
    return {"approvals": items}


def _check_fields(value: JsonObject, fields: Mapping[str, str]) -> None:
    for name, kind in fields.items():
        if not _is(value.get(name), kind):
            raise GatewayAnswerError(f"the gateway sent a wrong or missing field: {name}")


def _is(value: JsonValue, kind: str) -> bool:
    if isinstance(value, bool):  # bool is an int in Python, not in JSON
        return kind == "boolean"
    return isinstance(value, _PYTHON_TYPES[kind])
