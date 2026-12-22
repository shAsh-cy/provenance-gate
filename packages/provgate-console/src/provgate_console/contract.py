"""What the console accepts from the gateway.

Responsibility: parse gateway JSON and check it in full against the shared
contract, ``schemas/events.schema.json`` version 1 and the approval in
``schemas/console.schema.json``. ``shapes.json`` is a copy of both, written by
``scripts/write_schemas.py``. Accepted events are forwarded with the same
content; anything else is refused with a fixed text. An event type that is not
the gateway's (``link`` above all) must never pass, because the console speaks
for itself in ``link`` events.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from importlib import resources
from typing import NoReturn, cast

from provgate_console.errors import GatewayAnswerError
from provgate_console.shapes import JsonObject, JsonValue, Shapes

EVENTS_SCHEMA_VERSION = 1

_FILE = json.loads(resources.files("provgate_console").joinpath("shapes.json").read_text("utf-8"))
_EVENTS = Shapes(cast(JsonObject, _FILE["events"]))
_CONSOLE = Shapes(cast(JsonObject, _FILE["console"]))


@dataclass(frozen=True, slots=True)
class Approvals:
    """The approvals that fit the contract, and how many did not."""

    items: list[JsonValue]
    dropped: int

    def to_json(self) -> JsonObject:
        return {"approvals": self.items, "dropped": self.dropped}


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


def check_event(event: JsonObject) -> None:
    """Refuse what is not a gateway event of schema version 1."""
    if not _EVENTS.fits_variant(event):
        raise GatewayAnswerError("the gateway sent an event outside the contract")


def check_approval(approval: JsonObject) -> JsonObject:
    if not _CONSOLE.fits_definition(approval, "approval"):
        raise GatewayAnswerError("the gateway sent an approval outside the contract")
    return approval


def check_approvals(answer: JsonObject) -> Approvals:
    items = answer.get("approvals")
    if not isinstance(items, list):
        raise GatewayAnswerError("the gateway sent no list of approvals")
    good = [item for item in items if _CONSOLE.fits_definition(item, "approval")]
    return Approvals(good, len(items) - len(good))
