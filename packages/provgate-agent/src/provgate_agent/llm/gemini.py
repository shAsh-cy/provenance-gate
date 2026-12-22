"""Gemini's native ``generateContent`` format, with its structured outputs.

Responsibility: translate an :class:`LLMRequest` into a ``generateContent``
body and its answer into an :class:`LLMResponse`. A JSON Schema is sent as
``generationConfig.responseFormat.text.schema`` after :func:`gemini_schema`
rewrites it into the subset Google documents as enforced
(https://aistudio.google.com/docs/structured-output, read 2026-12-21).
Thought signatures are carried on tool calls, because Gemini 3 answers 400
when a function call comes back without its own. The rewritten schema accepts
more than the original; every answer is validated in full by its reader
(ADR 0075). This module must not perform I/O or put response text into an
exception.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from provgate.canonical import JsonObject, JsonValue

from provgate_agent.llm.errors import ProviderHTTPError
from provgate_agent.llm.wires import (
    HTTP_OK,
    Answer,
    ModelSettings,
    WireName,
    answered_tools,
    declarations,
    ordered,
    read_arguments,
    read_count,
)
from provgate_agent.ports import LLMMessage, LLMRequest, LLMResponse, LLMToolCall, Usage

OPENAI_SUFFIX = "/openai"
"""End of the base URL of Google's OpenAI-compatible route; the native route has none."""
FINISH_REASONS = {"STOP": "stop", "MAX_TOKENS": "length"}
NOT_THE_MODEL = frozenset({"MISSING_THOUGHT_SIGNATURE", "PUP_LIMITED_DISABLED"})
"""Reasons to stop that name the request (see also ``lacks_signature``) or the account. Every
other one, also ``MALFORMED_FUNCTION_CALL``, ``MALFORMED_RESPONSE``, ``UNEXPECTED_TOOL_CALL``
and ``SAFETY``, is an answer of the model, possibly without text or calls."""
THINKING_LEVELS = {False: "minimal", True: "high"}
"""Gemini 3 cannot turn thinking off; ``minimal`` is its lowest documented level."""


@dataclass(frozen=True, slots=True)
class GeminiNativeWire:
    """``POST {base}/models/{model}:generateContent`` with an ``x-goog-api-key`` header."""

    name: WireName = "gemini-native"

    def url(self, base_url: str, model: str) -> str:
        base = base_url.rstrip("/").removesuffix(OPENAI_SUFFIX)
        return f"{base}/models/{model}:generateContent"

    def auth_headers(self, key: str) -> dict[str, str]:
        return {"x-goog-api-key": key}

    def body(self, request: LLMRequest, settings: ModelSettings) -> JsonObject:
        body: JsonObject = {"contents": _contents(request.messages)}
        system: list[JsonValue] = [
            {"text": m.content} for m in request.messages if m.role == "system"
        ]
        if system:
            body["systemInstruction"] = {"parts": system}
        if request.tools:
            body["tools"] = [{"functionDeclarations": [_tool(f) for f in declarations(request)]}]
            if request.tool_choice == "none":
                body["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}
        body["generationConfig"] = _generation(request, settings.think.get(request.purpose))
        return body

    def parse(self, data: JsonObject, provider: str) -> Answer:
        candidates = data.get("candidates")
        candidate = candidates[0] if isinstance(candidates, list) and candidates else None
        if not isinstance(candidate, dict) or "error" in data:
            raise ProviderHTTPError(provider, HTTP_OK)
        if candidate.get("finishReason") in NOT_THE_MODEL:
            raise ProviderHTTPError(provider, HTTP_OK)
        content = candidate.get("content")
        raw = content.get("parts") if isinstance(content, dict) else None
        parts = [p for p in raw if isinstance(p, dict)] if isinstance(raw, list) else []
        usage = _usage(data.get("usageMetadata"))
        finish, model = candidate.get("finishReason"), data.get("modelVersion")
        response = LLMResponse(
            content=_text(parts),
            tool_calls=_calls(parts),
            usage=usage,
            finish_reason=_finish(finish),
            provider=provider,
            model=model if isinstance(model, str) else "",
        )
        return Answer(response, usage.input_tokens + usage.output_tokens)


# ---- request ----------------------------------------------------------------------------


def _generation(request: LLMRequest, think: bool | None) -> JsonObject:
    config: JsonObject = {
        "temperature": request.temperature,
        "seed": request.seed,
        "maxOutputTokens": request.max_tokens,
    }
    if think is not None:
        config["thinkingConfig"] = {"thinkingLevel": THINKING_LEVELS[think]}
    if request.json_schema is not None:
        config["responseFormat"] = {
            "text": {
                "mimeType": "APPLICATION_JSON",
                "schema": gemini_schema(request.json_schema),
            }
        }
    return config


def _tool(function: JsonObject) -> JsonObject:
    out: JsonObject = {k: function[k] for k in ("name", "description") if k in function}
    if "parameters" in function:
        out["parametersJsonSchema"] = function["parameters"]
    return out


def _contents(messages: Sequence[LLMMessage]) -> list[JsonValue]:
    """The turns. The results of one step's parallel calls go back in one user turn."""
    contents: list[JsonValue] = []
    results: list[JsonValue] = []
    for message, tool_name in zip(messages, answered_tools(messages), strict=True):
        if message.role == "tool":
            if not results:
                contents.append({"role": "user", "parts": results})
            results.append(_function_response(message, tool_name or ""))
            continue
        results = []
        if message.role == "user":
            contents.append({"role": "user", "parts": [{"text": message.content}]})
        elif message.role == "assistant":
            contents.append({"role": "model", "parts": _model_parts(message)})
    return contents


def _function_response(message: LLMMessage, tool_name: str) -> JsonObject:
    response: JsonObject = {"name": tool_name, "response": {"result": message.content}}
    if message.tool_call_id is not None:
        response["id"] = message.tool_call_id
    return {"functionResponse": response}


def _model_parts(message: LLMMessage) -> list[JsonValue]:
    parts: list[JsonValue] = []
    if message.content or not message.tool_calls:
        parts.append({"text": message.content})
    for call in message.tool_calls:
        function: JsonObject = {"id": call.id, "name": call.name, "args": ordered(call.arguments)}
        part: JsonObject = {"functionCall": function}
        if call.signature is not None:
            part["thoughtSignature"] = call.signature
        parts.append(part)
    return parts


# ---- answer -----------------------------------------------------------------------------


def _text(parts: Sequence[JsonObject]) -> str | None:
    texts = [
        t for p in parts if p.get("thought") is not True and isinstance(t := p.get("text"), str)
    ]
    return "".join(texts) if texts else None


def _calls(parts: Sequence[JsonObject]) -> tuple[LLMToolCall, ...]:
    calls: list[LLMToolCall] = []
    for part in parts:
        function = part.get("functionCall")
        if not isinstance(function, dict):
            continue
        call_id, name, signature = (
            function.get("id"),
            function.get("name"),
            part.get("thoughtSignature"),
        )
        calls.append(
            LLMToolCall(
                call_id if isinstance(call_id, str) and call_id else f"call_{len(calls)}",
                name if isinstance(name, str) else "",
                read_arguments(function.get("args")),
                signature if isinstance(signature, str) else None,
            )
        )
    return tuple(calls)


def _finish(reason: JsonValue) -> str:
    if not isinstance(reason, str):
        return "stop"
    return FINISH_REASONS.get(reason, reason.lower())


def _usage(raw: JsonValue) -> Usage:
    """Thinking tokens are output tokens: they are billed and count against the limit."""
    if not isinstance(raw, dict):
        return Usage()
    output = read_count(raw.get("candidatesTokenCount")) + read_count(raw.get("thoughtsTokenCount"))
    return Usage(read_count(raw.get("promptTokenCount")), output)


# ---- schema -----------------------------------------------------------------------------

_UNENFORCED = frozenset({"$schema", "$id", "pattern", "minLength", "maxLength", "uniqueItems"})
"""Keywords Google documents as ignored, or does not list."""
_COSTLY = frozenset({"minimum", "maximum", "minItems", "maxItems"})
"""Supported, but they enlarge the state machine whose limit answers 400; they stay in
the text of the prompt and are checked when the answer is validated."""
_DROPPED = _UNENFORCED | _COSTLY
_SCALARS: tuple[JsonValue, ...] = (
    {"type": "string"},
    {"type": "number"},
    {"type": "boolean"},
    {"type": "null"},
)


def gemini_schema(schema: JsonObject) -> JsonObject:
    """``schema`` in the enforced subset: ``const`` as a one-value ``enum``, ``oneOf`` as
    ``anyOf``, a list of types as ``anyOf``, "any value" as a union of scalars and lists of
    scalars, no bounds, and no definition that requires itself."""
    out = _rewrite(schema)
    definitions = out.get("$defs")
    if isinstance(definitions, dict):
        out["$defs"] = {n: _bounded(n, d) for n, d in definitions.items()}
    return out


def _rewrite(schema: JsonValue) -> JsonObject:
    if not isinstance(schema, dict) or not schema:
        lists: JsonValue = {"type": "array", "items": {"anyOf": list(_SCALARS)}}
        return {"anyOf": [*_SCALARS, lists]}
    types = schema.get("type")
    if isinstance(types, list):
        return {"anyOf": [_rewrite({**schema, "type": t}) for t in types]}
    out: JsonObject = {}
    for key, value in schema.items():
        if key in _DROPPED:
            continue
        if key == "const":
            out.update(_enum([value]))
        elif key == "enum" and isinstance(value, list):
            out.update(_enum(value))
        elif key in ("oneOf", "anyOf") and isinstance(value, list):
            out["anyOf"] = [_rewrite(v) for v in value]
        elif key in ("properties", "$defs") and isinstance(value, dict):
            out[key] = {name: _rewrite(v) for name, v in value.items()}
        elif key == "items" or (key == "additionalProperties" and isinstance(value, dict)):
            out[key] = _rewrite(value)
        else:
            out[key] = value
    return out


def _enum(values: list[JsonValue]) -> JsonObject:
    kind = "integer" if all(isinstance(v, int) for v in values) else "string"
    return {"type": kind, "enum": values}


def _bounded(name: str, definition: JsonValue) -> JsonValue:
    """A union whose branch requires the union itself (a list type's ``items``): inside that
    branch, only the other branches are offered. Google advises against required recursion."""
    branches = definition.get("anyOf") if isinstance(definition, dict) else None
    if not isinstance(branches, list):
        return definition
    itself: JsonValue = {"$ref": f"#/$defs/{name}"}
    plain = [b for b in branches if not _requires(b, itself)]
    if not plain or len(plain) == len(branches):
        return definition
    return {"anyOf": [_replace(b, itself, {"anyOf": plain}) for b in branches]}


def _requires(branch: JsonValue, target: JsonValue) -> bool:
    properties = branch.get("properties") if isinstance(branch, dict) else None
    required = branch.get("required") if isinstance(branch, dict) else None
    if not isinstance(properties, dict) or not isinstance(required, list):
        return False
    return any(properties.get(r) == target for r in required if isinstance(r, str))


def _replace(branch: JsonValue, target: JsonValue, value: JsonValue) -> JsonValue:
    if not isinstance(branch, dict) or not _requires(branch, target):
        return branch
    properties = branch["properties"]
    assert isinstance(properties, dict)
    return {**branch, "properties": {k: value if v == target else v for k, v in properties.items()}}
