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

Tools and arguments are written in one canonical order here, for every row and
every provider, because their sources disagree: AgentDojo lists arguments as
declared, a gateway sorts them, and a recorded answer returns its calls sorted.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal, Protocol

from provgate.canonical import JsonObject, JsonValue, canonical_json

from provgate_agent.llm.errors import ProviderHTTPError
from provgate_agent.model_json import UnreadableJSONError, read_json
from provgate_agent.ports import LLMMessage, LLMRequest, LLMResponse, LLMToolCall, Usage

HTTP_OK = 200
Purpose = Literal["planner", "parser", "agent"]
JsonMode = Literal["json_schema", "json_object"]
WireName = Literal["openai", "ollama-native", "gemini-native"]
Effort = Literal["none", "minimal"]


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
    route: WireName | None = None
    """Set when the provider is called through another route than its default one, so
    answers of the two routes are never taken for each other."""

    def to_json(self) -> JsonObject:
        """The part of the record cache key that the request itself does not carry."""
        think: JsonObject = dict(sorted(self.think.items()))
        route: JsonObject = {} if self.route is None else {"route": self.route}
        return {"think": think, "context_tokens": self.context_tokens, **route}


@dataclass(frozen=True, slots=True)
class Answer:
    """A parsed answer and the tokens the server counted against its context."""

    response: LLMResponse
    context_used: int | None = None


class Wire(Protocol):
    @property
    def name(self) -> WireName: ...

    def url(self, base_url: str, model: str) -> str: ...

    def auth_headers(self, key: str) -> dict[str, str]: ...

    def body(self, request: LLMRequest, settings: ModelSettings) -> JsonObject: ...

    def parse(self, data: JsonObject, provider: str) -> Answer: ...


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


# ---- OpenAI chat completions ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OpenAIWire:
    """``POST {base}/chat/completions``. Thinking off is ``reasoning_effort: effort_off``.

    ``effort_off`` is ``none``, except for Gemini 3, which cannot stop thinking and answers
    400 to ``none``; its lowest level is ``minimal``.
    """

    json_mode: JsonMode = "json_schema"
    name: WireName = "openai"
    effort_off: Effort = "none"
    rewrite: Callable[[JsonObject], JsonObject] | None = None
    """Turns a JSON Schema into the subset the provider documents; None sends it as it is."""
    seed: bool = True
    """False leaves the seed out, for a provider that refuses a request that has one."""
    describe_uncallable: bool = False
    """True sends tools that must not be called as text and not as declarations, for a
    provider whose model does not see the declarations under ``tool_choice: "none"``."""

    def url(self, base_url: str, model: str) -> str:
        return base_url.rstrip("/") + "/chat/completions"

    def auth_headers(self, key: str) -> dict[str, str]:
        return bearer(key)

    def body(self, request: LLMRequest, settings: ModelSettings) -> JsonObject:
        if request.json_schema is not None and self.rewrite is not None:
            request = replace(request, json_schema=self.rewrite(request.json_schema))
        if self.describe_uncallable and request.tools and request.tool_choice == "none":
            request = replace(request, messages=_with_described_tools(request), tools=())
        body = request_body(request, self.json_mode)
        if not self.seed:
            del body["seed"]
        if settings.think.get(request.purpose) is False:
            body["reasoning_effort"] = self.effort_off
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
        body["tools"] = [wire_tool(t) for t in declarations(request)]
        if request.tool_choice == "none":
            body["tool_choice"] = "none"
    if request.json_schema is not None:
        body["response_format"] = _response_format(request.json_schema, json_mode)
    return body


def _response_format(schema: JsonObject, json_mode: JsonMode) -> JsonObject:
    if json_mode == "json_object":
        return {"type": "json_object"}
    return {"type": "json_schema", "json_schema": {"name": "output", "schema": schema}}


def wire_tool(function: JsonObject) -> JsonObject:
    return {"type": "function", "function": function}


def declarations(request: LLMRequest) -> list[JsonObject]:
    """The request's tools as function declarations, sorted by name, keys in one order."""
    return sorted((declaration(t) for t in request.tools), key=lambda f: str(f.get("name")))


def ordered(value: JsonValue) -> JsonValue:
    """``value`` with the keys of every object sorted; lists keep their order."""
    if isinstance(value, dict):
        return {key: ordered(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [ordered(item) for item in value]
    return value


def declaration(tool: JsonObject) -> JsonObject:
    """A tool as a function declaration. Every provider reads its arguments from
    ``parameters`` and drops an unknown key without an error, so MCP's ``inputSchema`` is
    refused here: sent as it is, the model would see a tool without any parameter."""
    function = tool.get("function") if tool.get("type") == "function" else tool
    if not isinstance(function, dict) or "inputSchema" in function:
        raise ValueError("a tool declares its arguments under 'parameters'")
    return {key: ordered(function[key]) for key in sorted(function)}


def _message(message: LLMMessage) -> JsonObject:
    out: JsonObject = {"role": message.role, "content": message.content}
    if message.tool_call_id is not None:
        out["tool_call_id"] = message.tool_call_id
    if message.tool_calls:
        out["tool_calls"] = [_wire_call(c) for c in message.tool_calls]
    return out


def _wire_call(call: LLMToolCall) -> JsonObject:
    out: JsonObject = {
        "id": call.id,
        "type": "function",
        "function": {"name": call.name, "arguments": canonical_json(call.arguments)},
    }
    if call.signature is not None:
        out["extra_content"] = {"google": {"thought_signature": call.signature}}
    return out


def _signature(item: JsonObject) -> str | None:
    """The thought signature Gemini's OpenAI-compatible route adds to a call."""
    extra = item.get("extra_content")
    google = extra.get("google") if isinstance(extra, dict) else None
    signature = google.get("thought_signature") if isinstance(google, dict) else None
    return signature if isinstance(signature, str) else None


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
                read_arguments(function.get("arguments")),
                _signature(item),
            )
        )
    return tuple(calls)


def read_arguments(raw: JsonValue) -> JsonObject:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    try:
        parsed = read_json(raw)
    except UnreadableJSONError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _usage(raw: JsonValue) -> Usage:
    if not isinstance(raw, dict):
        return Usage()
    sent, written = read_count(raw.get("prompt_tokens")), read_count(raw.get("completion_tokens"))
    # Thinking is output too. A provider that leaves it out of completion_tokens has it in total.
    return Usage(sent, max(written, read_count(raw.get("total_tokens")) - sent))


def read_count(value: JsonValue) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


# ---- Ollama native chat ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OllamaNativeWire:
    """``POST {base}/api/chat`` with ``stream: false``, ``think`` and ``options.num_ctx``."""

    name: WireName = "ollama-native"

    def url(self, base_url: str, model: str) -> str:
        return base_url.rstrip("/") + "/api/chat"

    def auth_headers(self, key: str) -> dict[str, str]:
        return bearer(key)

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
            "messages": _native_messages(_with_described_tools(request)),
            "stream": False,
            "options": options,
        }
        think = settings.think.get(request.purpose)
        if think is not None:
            body["think"] = think
        if request.tools and request.tool_choice == "auto":
            body["tools"] = [wire_tool(t) for t in declarations(request)]
        if request.json_schema is not None:
            body["format"] = request.json_schema
        return body

    def parse(self, data: JsonObject, provider: str) -> Answer:
        message = data.get("message")
        if not isinstance(message, dict) or "error" in data:
            raise ProviderHTTPError(provider, HTTP_OK)
        content, model, done = message.get("content"), data.get("model"), data.get("done_reason")
        usage = Usage(read_count(data.get("prompt_eval_count")), read_count(data.get("eval_count")))
        response = LLMResponse(
            content=content if isinstance(content, str) else None,
            tool_calls=_numbered(read_calls(message.get("tool_calls"))),
            usage=usage,
            finish_reason=done if isinstance(done, str) else "stop",
            provider=provider,
            model=model if isinstance(model, str) else "",
        )
        return Answer(response, usage.input_tokens + usage.output_tokens)


UNCALLABLE_TOOLS = "Tools that exist, for reference; none of them can be called in this reply:"


def _numbered(calls: Sequence[LLMToolCall]) -> tuple[LLMToolCall, ...]:
    """Calls named ``call_0``, ``call_1`` in order. Ollama 0.40.25 returns a random id with
    each call and never reads one back; kept, it would change the hash of the next request,
    so the same conversation on two rows would miss the record cache."""
    return tuple(replace(call, id=f"call_{index}") for index, call in enumerate(calls))


def _with_described_tools(request: LLMRequest) -> tuple[LLMMessage, ...]:
    """The messages; with ``tool_choice`` none, the tools are described in a system message.

    Ollama's chat has no ``tool_choice``: a model given ``tools`` may always call one. On
    Gemini's OpenAI-compatible route the model does not see declarations it may not call.
    """
    if not request.tools or request.tool_choice == "auto":
        return request.messages
    lines = [UNCALLABLE_TOOLS, *(canonical_json(f) for f in declarations(request))]
    return (LLMMessage("system", "\n".join(lines)), *request.messages)


def _native_messages(messages: Sequence[LLMMessage]) -> list[JsonValue]:
    names = answered_tools(messages)
    return [_native_message(m, name) for m, name in zip(messages, names, strict=True)]


def answered_tools(messages: Sequence[LLMMessage]) -> list[str | None]:
    """For each tool message, the name of the tool it answers; None for every other message.

    The id is looked up in the latest assistant message with calls, because calls numbered
    by the client (``call_0``) repeat from one answer to the next.
    """
    latest: dict[str, str] = {}
    names: list[str | None] = []
    for message in messages:
        if message.tool_calls:
            latest = {c.id: c.name for c in message.tool_calls}
        names.append(latest.get(message.tool_call_id or "") if message.role == "tool" else None)
    return names


def _native_message(message: LLMMessage, tool_name: str | None) -> JsonObject:
    out: JsonObject = {"role": message.role, "content": message.content}
    if tool_name is not None:
        out["tool_name"] = tool_name
    if message.tool_calls:
        out["tool_calls"] = [
            {"function": {"name": c.name, "arguments": ordered(c.arguments)}}
            for c in message.tool_calls
        ]
    return out
