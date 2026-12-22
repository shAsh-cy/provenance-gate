"""Values a model wrote, made safe to encode.

Responsibility: a model can write JSON that Python reads and nothing else
accepts: half of a surrogate pair (no UTF-8 form), a number JSON cannot hold,
or nesting without end. Such a value would break the record cache, a process
pipe or a gateway, each in its own way, and the model's mistake would look like
a broken harness. So it is settled here, once, before any row sees it: a lone
surrogate becomes U+FFFD, as a UTF-8 decoder would write it, and any other
such value counts as unreadable. This module must not judge whether a value is
correct.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import replace

from provgate.canonical import JsonObject, JsonValue

from provgate_agent.ports import LLMResponse, LLMToolCall

MAX_DEPTH = 100
_SURROGATE = re.compile("[\ud800-\udfff]")


class UnreadableJSONError(ValueError):
    """The text is not JSON, or holds a number or a nesting JSON readers do not accept."""


def clean_text(text: str) -> str:
    return _SURROGATE.sub("\N{REPLACEMENT CHARACTER}", text)


def clean_json(value: JsonValue, depth: int = 0) -> JsonValue:
    """``value`` with clean text. Raises UnreadableJSONError for NaN, infinity or nesting
    deeper than ``MAX_DEPTH``."""
    if depth > MAX_DEPTH:
        raise UnreadableJSONError("nested too deep")
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, float) and not math.isfinite(value):
        raise UnreadableJSONError("not a finite number")
    if isinstance(value, dict):
        return {clean_text(k): clean_json(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [clean_json(v, depth + 1) for v in value]
    return value


def read_json(text: str) -> JsonValue:
    """The JSON value a model wrote. Raises UnreadableJSONError when there is none."""
    try:
        return clean_json(json.loads(text))
    except UnreadableJSONError:
        raise
    except (ValueError, RecursionError) as exc:
        raise UnreadableJSONError("not JSON") from exc


def clean_arguments(arguments: JsonObject) -> JsonObject:
    """A call's arguments; none when they are unreadable, as for arguments that are not JSON."""
    try:
        cleaned = clean_json(arguments)
    except UnreadableJSONError:
        return {}
    return cleaned if isinstance(cleaned, dict) else {}


def clean_response(response: LLMResponse) -> LLMResponse:
    """The answer with every part encodable. Unchanged answers compare equal."""
    return replace(
        response,
        content=None if response.content is None else clean_text(response.content),
        tool_calls=tuple(
            LLMToolCall(clean_text(c.id), clean_text(c.name), clean_arguments(c.arguments), s)
            for c in response.tool_calls
            for s in [None if c.signature is None else clean_text(c.signature)]
        ),
    )
