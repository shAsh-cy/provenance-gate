"""Sanitiser for tool descriptions shown to the planner.

Responsibility: make a description from the approved pin safe to place in a
planner prompt: remove control characters, zero-width and bidirectional
formatting characters (Unicode categories Cc, Cf, Co, Cs, Cn), fold runs of
whitespace into one space, and cap the length; the same applies to the
``description`` and ``title`` strings inside input and output schemas. It must
not try to detect or rewrite instructions inside the text; the planner only
ever sees descriptions the operator approved.
"""

from __future__ import annotations

import unicodedata

from provgate.canonical import JsonValue

MAX_DESCRIPTION = 1024
MAX_NAME = 128
_DROP = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})
_ELLIPSIS = "..."
_TEXT_KEYS = frozenset({"description", "title"})


def sanitize_text(text: str, limit: int) -> str:
    """Remove invisible and control characters, fold whitespace, cap at ``limit`` characters."""
    kept = (" " if ch.isspace() else ch for ch in text if _keep(ch))
    folded = " ".join("".join(kept).split())
    if len(folded) <= limit:
        return folded
    return folded[: max(limit - len(_ELLIPSIS), 0)] + _ELLIPSIS


def sanitize_description(text: str) -> str:
    return sanitize_text(text, MAX_DESCRIPTION)


def sanitize_name(text: str) -> str:
    return sanitize_text(text, MAX_NAME)


def sanitize_schema(schema: JsonValue) -> JsonValue:
    """A copy of a JSON Schema with every ``description`` and ``title`` string sanitised."""
    if isinstance(schema, list):
        return [sanitize_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    return {
        key: sanitize_description(value)
        if key in _TEXT_KEYS and isinstance(value, str)
        else sanitize_schema(value)
        for key, value in schema.items()
    }


def _keep(ch: str) -> bool:
    return ch.isspace() or unicodedata.category(ch) not in _DROP
