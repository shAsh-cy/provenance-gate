"""One OpenAI-compatible chat-completions client for every provider.

Responsibility: translate an :class:`LLMRequest` into a ``POST
{base_url}/chat/completions`` body (messages, tools, JSON response format,
temperature, max tokens, seed), send it with the provider's key, and translate
the answer into an :class:`LLMResponse` with usage. Before sending it asks the
:class:`QuotaGate`; after a success it records usage. On HTTP 429 it retries at
most twice with backoff, then marks the provider exhausted and raises
:class:`QuotaExhaustedError`. It must never log the API key or put it, a
request body or response text into an exception.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

import httpx
from provgate.canonical import JsonObject, JsonValue, canonical_json

from provgate_agent.llm.errors import (
    ProviderHTTPError,
    ProviderTransportError,
    ProviderUnavailableError,
    QuotaExhaustedError,
)
from provgate_agent.ports import LLMMessage, LLMRequest, LLMResponse, LLMToolCall, QuotaGate, Usage

HTTP_OK = 200
HTTP_TOO_MANY = 429
MAX_RETRIES = 2
CHARS_PER_TOKEN = 4
JsonMode = Literal["json_schema", "json_object"]


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    name: str
    base_url: str
    model: str
    api_key: Callable[[], str | None]
    """Returns the key, or None when it is not configured. Called per request."""
    timeout_seconds: float = 60.0
    json_mode: JsonMode = "json_schema"
    backoff_seconds: tuple[float, ...] = (2.0, 8.0)

    def __repr__(self) -> str:
        return (
            f"ProviderConfig(name={self.name!r}, base_url={self.base_url!r}, model={self.model!r})"
        )


class OpenAICompatClient:
    """An LLMClient over any OpenAI-compatible chat-completions endpoint."""

    def __init__(
        self,
        provider: ProviderConfig,
        quota: QuotaGate,
        http: httpx.AsyncClient,
        sleep: Callable[[float], Awaitable[None]],
    ) -> None:
        self._provider = provider
        self._quota = quota
        self._http = http
        self._sleep = sleep
        self.requests_sent = 0

    @property
    def model(self) -> str:
        return self._provider.model

    async def complete(self, request: LLMRequest) -> LLMResponse:
        provider = self._provider
        key = provider.api_key()
        if not key:
            raise ProviderUnavailableError(provider.name)
        if not self._quota.allow(provider.name, request.model, estimate_tokens(request)):
            raise QuotaExhaustedError(provider.name, request.model)
        body = request_body(request, provider.json_mode)
        data = await self._post_with_retries(key, body, request.model)
        response = parse_response(data, provider.name)
        self._quota.record(provider.name, request.model, response.usage)
        return response

    async def _post_with_retries(self, key: str, body: JsonObject, model: str) -> JsonObject:
        provider = self._provider
        for attempt in range(MAX_RETRIES + 1):
            status, data = await self._post(key, body)
            if status == HTTP_OK:
                return data
            if status != HTTP_TOO_MANY:
                raise ProviderHTTPError(provider.name, status)
            if attempt < MAX_RETRIES:
                await self._sleep(_backoff(provider.backoff_seconds, attempt))
        self._quota.exhausted(provider.name, model)
        raise QuotaExhaustedError(provider.name, model)

    async def _post(self, key: str, body: JsonObject) -> tuple[int, JsonObject]:
        provider = self._provider
        url = provider.base_url.rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        self.requests_sent += 1
        try:
            reply = await self._http.post(
                url, content=canonical_json(body), headers=headers, timeout=provider.timeout_seconds
            )
        except httpx.HTTPError as exc:
            raise ProviderTransportError(provider.name, type(exc).__name__) from None
        if reply.status_code != HTTP_OK:
            return reply.status_code, {}
        try:
            data = reply.json()
        except ValueError:
            raise ProviderHTTPError(provider.name, reply.status_code) from None
        if not isinstance(data, dict):
            raise ProviderHTTPError(provider.name, reply.status_code)
        return HTTP_OK, data


def _backoff(schedule: tuple[float, ...], attempt: int) -> float:
    if not schedule:
        return 0.0
    return schedule[min(attempt, len(schedule) - 1)]


def estimate_tokens(request: LLMRequest) -> int:
    """A rough upper estimate for the quota check: prompt characters / 4 plus max tokens."""
    prompt = sum(len(m.content) for m in request.messages)
    return prompt // CHARS_PER_TOKEN + request.max_tokens


def request_body(request: LLMRequest, json_mode: JsonMode) -> JsonObject:
    body: JsonObject = {
        "model": request.model,
        "messages": [_message(m) for m in request.messages],
        "temperature": request.temperature,
        "max_tokens": request.max_tokens,
        "seed": request.seed,
    }
    if request.tools:
        body["tools"] = [_tool(t) for t in request.tools]
    if request.json_schema is not None:
        body["response_format"] = _response_format(request.json_schema, json_mode)
    return body


def _response_format(schema: JsonObject, json_mode: JsonMode) -> JsonObject:
    if json_mode == "json_object":
        return {"type": "json_object"}
    return {"type": "json_schema", "json_schema": {"name": "output", "schema": schema}}


def _tool(tool: JsonObject) -> JsonObject:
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
    if not isinstance(choice, dict):
        raise ProviderHTTPError(provider, HTTP_OK)
    message = choice.get("message")
    message = message if isinstance(message, dict) else {}
    content = message.get("content")
    model = data.get("model")
    finish = choice.get("finish_reason")
    return LLMResponse(
        content=content if isinstance(content, str) else None,
        tool_calls=_read_calls(message.get("tool_calls")),
        usage=_usage(data.get("usage")),
        finish_reason=finish if isinstance(finish, str) else "stop",
        provider=provider,
        model=model if isinstance(model, str) else "",
    )


def _read_calls(raw: JsonValue) -> tuple[LLMToolCall, ...]:
    calls: list[LLMToolCall] = []
    for item in raw if isinstance(raw, list) else []:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(item, dict) or not isinstance(function, dict):
            continue
        call_id, name = item.get("id"), function.get("name")
        calls.append(
            LLMToolCall(
                call_id if isinstance(call_id, str) else "",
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
    prompt, completion = raw.get("prompt_tokens"), raw.get("completion_tokens")
    return Usage(
        prompt if isinstance(prompt, int) else 0,
        completion if isinstance(completion, int) else 0,
    )
