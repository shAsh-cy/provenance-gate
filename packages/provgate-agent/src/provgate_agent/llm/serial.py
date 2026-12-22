"""JSON form of LLM responses, for the record cache and for ScriptedLLM fixtures.

Responsibility: a stable, lossless mapping between :class:`LLMResponse` and
JSON. Fixture content may be a JSON object, which is stored as its canonical
serialisation. This module must not perform I/O.
"""

from __future__ import annotations

from provgate.canonical import JsonObject, JsonValue, canonical_json

from provgate_agent.ports import LLMResponse, LLMToolCall, Usage


class ResponseFormatError(ValueError):
    """A stored response does not have the expected shape."""


def response_to_json(response: LLMResponse) -> JsonObject:
    return {
        "content": response.content,
        "tool_calls": [c.to_json() for c in response.tool_calls],
        "usage": {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        },
        "finish_reason": response.finish_reason,
        "provider": response.provider,
        "model": response.model,
    }


def response_from_json(data: JsonValue) -> LLMResponse:
    if not isinstance(data, dict):
        raise ResponseFormatError("response must be an object")
    content = data.get("content")
    if isinstance(content, dict | list):
        content = canonical_json(content)
    if content is not None and not isinstance(content, str):
        raise ResponseFormatError("content must be a string, an object or null")
    return LLMResponse(
        content=content,
        tool_calls=tuple(_tool_call(c) for c in _list(data.get("tool_calls", []))),
        usage=_usage(data.get("usage", {})),
        finish_reason=_str(data, "finish_reason", "stop"),
        provider=_str(data, "provider", "scripted"),
        model=_str(data, "model", "scripted"),
    )


def _list(value: JsonValue) -> list[JsonValue]:
    if not isinstance(value, list):
        raise ResponseFormatError("expected a list")
    return value


def _str(data: JsonObject, key: str, default: str) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ResponseFormatError(f"{key} must be a string")
    return value


def _int(data: JsonObject, key: str) -> int:
    value = data.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ResponseFormatError(f"{key} must be an integer")
    return value


def _usage(raw: JsonValue) -> Usage:
    if not isinstance(raw, dict):
        raise ResponseFormatError("usage must be an object")
    return Usage(_int(raw, "input_tokens"), _int(raw, "output_tokens"))


def _tool_call(raw: JsonValue) -> LLMToolCall:
    if not isinstance(raw, dict):
        raise ResponseFormatError("tool call must be an object")
    arguments = raw.get("arguments", {})
    if not isinstance(arguments, dict):
        raise ResponseFormatError("tool call arguments must be an object")
    signature = _str(raw, "signature", "") or None
    return LLMToolCall(_str(raw, "id", ""), _str(raw, "name", ""), arguments, signature)
