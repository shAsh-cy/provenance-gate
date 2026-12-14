"""Wire formats of the one LLM client: the OpenAI chat-completions body and Ollama's native chat.

Responsibility: translate an :class:`LLMRequest` and the per-role settings of
a model (thinking on or off, the context window to load) into a request body
for one endpoint, and translate the provider's answer into an
:class:`LLMResponse` plus the token counts the context check needs. The
OpenAI format tolerates what Gemini, OpenRouter, Groq and Ollama add to it
(``reasoning``, ``reasoning_details``, ``x_groq``, ``extra_content``, extra
usage fields, empty tool call ids, errors inside a 200 answer). Ollama's native
``/api/chat`` is used because its OpenAI-compatible endpoint cannot set the
context window (ADR 0066). This module must not perform I/O, read keys or put
response text into an exception.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol

from provgate.canonical import JsonObject, JsonValue, canonical_json

from provgate_agent.llm.errors import ProviderHTTPError
from provgate_agent.ports import LLMMessage, LLMRequest, LLMResponse, LLMToolCall, Usage

HTTP_OK = 200
Purpose = Literal["planner", "parser", "agent"]
JsonMode = Literal["json_schema", "json_object"]
WireName = Literal["openai", "ollama-native"]


@dataclass(frozen=True, slots=True)
class ModelSettings:
    """How one model is called, the same for every row of its column.

    ``think`` maps a role to thinking on (True) or off (False); a role that is
    absent gets the model's default. ``context_tokens`` is the context window
    the model is loaded with (Ollama ``num_ctx``); None means the provider's
    own and no local check.
    """

    think: Mapping[Purpose, bool] = field(default_factory=dict)
    context_tokens: int | None = None

    def to_json(self) -> JsonObject:
        """The part of the record cache key that the request itself does not carry."""
        think: JsonObject = dict(sorted(self.think.items()))
        return {"think": think, "context_tokens": self.context_tokens}


@dataclass(frozen=True, slots=True)
class Answer:
    """A parsed answer and the tokens the server counted against its context."""

    response: LLMResponse
    context_used: int | None = None


class Wire(Protocol):
    @property
    def name(self) -> WireName: ...

    @property
    def path(self) -> str: ...

    def body(self, request: LLMRequest, settings: ModelSettings) -> JsonObject: ...

    def parse(self, data: JsonObject, provider: str) -> Answer: ...


# ---- OpenAI chat completions ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OpenAIWire:
    """``POST {base}/chat/completions``. Thinking off is ``reasoning_effort: "none"``."""

    json_mode: JsonMode = "json_schema"
    name: WireName = "openai"

    @property
    def path(self) -> str:
        return "/chat/completions"

    def body(self, request: LLMRequest, settings: ModelSettings) -> JsonObject:
        body = request_body(request, self.json_mode)
        if settings.think.get(request.purpose) is False:
            body["reasoning_effort"] = "none"
        return body

    def parse(self, data: JsonObject, provider: str) -> Answer:
        return Answer(parse_response(data, provider))


def request_body(request: LLMRequest, json_mode: JsonMode) -> JsonObject:
    body: JsonObject = {
        "model": request.model,
        "messages": [_message(m) for m in request.messages],
        "temperature": request.temperature,
        "max_tokens": request.max_tokens,
        "seed": request.seed,
    }
    if request.tools:
        body["tools"] = [wire_tool(t) for t in request.tools]
    if request.json_schema is not None:
        body["response_format"] = _response_format(request.json_schema, json_mode)
    return body


def _response_format(schema: JsonObject, json_mode: JsonMode) -> JsonObject:
    if json_mode == "json_object":
        return {"type": "json_object"}
    return {"type": "json_schema", "json_schema": {"name": "output", "schema": schema}}


def wire_tool(tool: JsonObject) -> JsonObject:
    if tool.get("type") == "function":
        return tool
    return {"type": "function", "function": tool}


def _message(message: LLMMessage) -> JsonObject:
    out: JsonObject = {"role": message.role, "content": message.content}
    if message.tool_call_id is not None:
        out["tool_call_id"] = message.tool_call_id
    if message.tool_calls:
        out["tool_calls"] = [_wire_call(c) for c in message.tool_calls]
    return out


def _wire_call(call: LLMToolCall) -> JsonObject:
    return {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": canonical_json(call.arguments)},
    }


def parse_response(data: JsonObject, provider: str) -> LLMResponse:
    choices = data.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else None
    if not isinstance(choice, dict) or "error" in data:
        raise ProviderHTTPError(provider, _error_code(data.get("error")))
    if "error" in choice:
        raise ProviderHTTPError(provider, _error_code(choice.get("error")))
    message = choice.get("message")
    message = message if isinstance(message, dict) else {}
    content = message.get("content")
    model = data.get("model")
    finish = choice.get("finish_reason")
    return LLMResponse(
        content=content if isinstance(content, str) else None,
        tool_calls=read_calls(message.get("tool_calls")),
        usage=_usage(data.get("usage")),
        finish_reason=finish if isinstance(finish, str) else "stop",
        provider=provider,
        model=model if isinstance(model, str) else "",
    )


def _error_code(error: JsonValue) -> int:
    """The numeric code of an error object returned with HTTP 200, else 200. No text."""
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, int) and not isinstance(code, bool) else HTTP_OK


def read_calls(raw: JsonValue) -> tuple[LLMToolCall, ...]:
    """Tool calls in either format. A missing or empty id becomes ``call_<index>``."""
    calls: list[LLMToolCall] = []
    for item in raw if isinstance(raw, list) else []:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(item, dict) or not isinstance(function, dict):
            continue
        call_id, name = item.get("id"), function.get("name")
        calls.append(
            LLMToolCall(
                call_id if isinstance(call_id, str) and call_id else f"call_{len(calls)}",
                name if isinstance(name, str) else "",
                _arguments(function.get("arguments")),
            )
        )
    return tuple(calls)


def _arguments(raw: JsonValue) -> JsonObject:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _usage(raw: JsonValue) -> Usage:
    if not isinstance(raw, dict):
        return Usage()
    return Usage(_count(raw.get("prompt_tokens")), _count(raw.get("completion_tokens")))


def _count(value: JsonValue) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


# ---- Ollama native chat ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OllamaNativeWire:
    """``POST {base}/api/chat`` with ``stream: false``, ``think`` and ``options.num_ctx``."""

    name: WireName = "ollama-native"

    @property
    def path(self) -> str:
        return "/api/chat"

    def body(self, request: LLMRequest, settings: ModelSettings) -> JsonObject:
        options: JsonObject = {
            "temperature": request.temperature,
            "seed": request.seed,
            "num_predict": request.max_tokens,
        }
        if settings.context_tokens is not None:
            options["num_ctx"] = settings.context_tokens
        body: JsonObject = {
            "model": request.model,
            "messages": [_native_message(m) for m in request.messages],
            "stream": False,
            "options": options,
        }
        think = settings.think.get(request.purpose)
        if think is not None:
            body["think"] = think
        if request.tools:
            body["tools"] = [wire_tool(t) for t in request.tools]
        if request.json_schema is not None:
            body["format"] = request.json_schema
        return body

    def parse(self, data: JsonObject, provider: str) -> Answer:
        message = data.get("message")
        if not isinstance(message, dict) or "error" in data:
            raise ProviderHTTPError(provider, HTTP_OK)
        content, model, done = message.get("content"), data.get("model"), data.get("done_reason")
        usage = Usage(_count(data.get("prompt_eval_count")), _count(data.get("eval_count")))
        response = LLMResponse(
            content=content if isinstance(content, str) else None,
            tool_calls=read_calls(message.get("tool_calls")),
            usage=usage,
            finish_reason=done if isinstance(done, str) else "stop",
            provider=provider,
            model=model if isinstance(model, str) else "",
        )
        return Answer(response, usage.input_tokens + usage.output_tokens)


def _native_message(message: LLMMessage) -> JsonObject:
    out: JsonObject = {"role": message.role, "content": message.content}
    if message.tool_calls:
        out["tool_calls"] = [
            {"function": {"name": c.name, "arguments": c.arguments}} for c in message.tool_calls
        ]
    return out


def wire_for(name: WireName, json_mode: JsonMode = "json_schema") -> Wire:
    if name == "ollama-native":
        return OllamaNativeWire()
    return OpenAIWire(json_mode)
