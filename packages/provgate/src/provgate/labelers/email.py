"""Labeler for mail tools.

Responsibility: label messages in a mail tool's ``structuredContent`` (either
``{"messages": [...]}`` or one message object). Subjects and bodies are
written by the sender and are ``untrusted``; a ``from`` address in the
operator's allow-list is ``trusted_tool`` (the mail server vouches for it, the
sender does not choose it). Confidentiality is ``user`` and the readers of a
message are the mailbox owner plus the message's ``to``, ``cc`` and ``bcc``
recipients. The whole result is the join of its messages. Addresses are
compared in lower case. It must not contact the mail server.
"""

from __future__ import annotations

from collections.abc import Iterable

from mcp_relay.types import JsonObject, JsonValue, ToolCall, ToolResult

from provgate.config import ToolSpec
from provgate.jsonpath import Path
from provgate.labelers.base import label_map
from provgate.labelmap import LabelMap
from provgate.labels import Confidentiality, Integrity, Label, Readers

RECIPIENT_FIELDS = ("to", "cc", "bcc")
_MESSAGE_FIELDS = ("from", "subject", "body", *RECIPIENT_FIELDS)


class EmailLabeler:
    __slots__ = ("_allowed", "_empty", "_owner")

    def __init__(self, owner: str, sender_allow_list: Iterable[str] = ()) -> None:
        self._owner = owner.lower()
        self._allowed = frozenset(a.lower() for a in sender_allow_list)
        self._empty = LabelMap.whole(
            Label(Integrity.UNTRUSTED, Confidentiality.USER, Readers.of(self._owner))
        )

    def label(self, call: ToolCall, result: ToolResult, spec: ToolSpec) -> LabelMap:
        messages = _messages(result.structured_content)
        if not messages:
            return self._empty
        entries: dict[Path, Label] = {}
        for path, message in messages:
            readers = Readers(frozenset({self._owner, *_recipients(message)}))
            entries[path] = Label(Integrity.UNTRUSTED, Confidentiality.USER, readers)
            if _address(message.get("from")) in self._allowed:
                entries[(*path, "from")] = Label(
                    Integrity.TRUSTED_TOOL, Confidentiality.USER, readers
                )
        root = Label.join_all(entries[p] for p, _ in messages)
        return label_map(root, entries)


def _messages(structured: JsonObject | None) -> list[tuple[Path, JsonObject]]:
    if structured is None:
        return []
    listed = structured.get("messages")
    if isinstance(listed, list):
        base: Path = ("structuredContent", "messages")
        return [((*base, i), m) for i, m in enumerate(listed) if isinstance(m, dict)]
    if any(field in structured for field in _MESSAGE_FIELDS):
        return [(("structuredContent",), structured)]
    return []


def _recipients(message: JsonObject) -> set[str]:
    out: set[str] = set()
    for field in RECIPIENT_FIELDS:
        value = message.get(field)
        items = value if isinstance(value, list) else [value]
        out.update(a for a in map(_address, items) if a)
    return out


def _address(value: JsonValue) -> str:
    """The bare lower-case address from ``a@b`` or ``Name <a@b>``; empty when absent."""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text.endswith(">") and "<" in text:
        text = text[text.rindex("<") + 1 : -1]
    return text.strip().lower()
