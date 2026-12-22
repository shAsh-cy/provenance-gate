"""The one LLM client for every provider.

Responsibility: send an :class:`LLMRequest` to a provider in its wire format
(OpenAI chat completions for every cloud provider, Ollama's native chat for
the local model, ADR 0066) with the model's fixed settings (thinking per role,
context window), and return an :class:`LLMResponse` with usage. Before sending
it refuses a request that would not fit the model's context window
(:class:`ContextExceededError`, counted, never sent and never cut), then asks
the :class:`QuotaGate`; after a success it records usage, the seconds the
request took and whether the server's count filled the context. On HTTP 429 it
waits the longer of its backoff and the server's ``Retry-After`` and retries
at most twice; a ``Retry-After`` beyond a minute, or a third 429, marks the
provider exhausted and raises :class:`QuotaExhaustedError`. An answer larger
than ``max_response_bytes`` is not read further. It must never log the API
key or put it, a request body or response text into an exception.
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime

import httpx
from provgate.canonical import JsonObject, canonical_json

from provgate_agent.llm.errors import (
    ContextExceededError,
    ProviderHTTPError,
    ProviderResponseTooLargeError,
    ProviderTransportError,
    ProviderUnavailableError,
    QuotaExhaustedError,
)
from provgate_agent.llm.wires import (
    JsonMode,
    ModelSettings,
    OpenAIWire,
    Wire,
    parse_response,
    request_body,
)
from provgate_agent.ports import LLMRequest, LLMResponse, QuotaGate

__all__ = [
    "ClientStats",
    "OpenAICompatClient",
    "ProviderConfig",
    "context_estimate",
    "estimate_tokens",
    "parse_response",
    "request_body",
]

HTTP_OK = 200
HTTP_TOO_MANY = 429
MAX_RETRIES = 2
MAX_RETRY_AFTER_SECONDS = 60.0
CHARS_PER_TOKEN = 4
CONTEXT_CHARS_PER_TOKEN = 3
"""Deliberately low, so the context check over-estimates. Measured on qwen3:8b
(ADR 0066): 4.4 characters a token on the largest planner prompt, more on agent
prompts."""
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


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
    wire: Wire | None = None
    """None means the OpenAI format with ``json_mode``."""
    settings: ModelSettings = field(default_factory=ModelSettings)
    max_response_bytes: int = MAX_RESPONSE_BYTES

    def __repr__(self) -> str:
        return (
            f"ProviderConfig(name={self.name!r}, base_url={self.base_url!r}, model={self.model!r})"
        )

    def wire_format(self) -> Wire:
        return self.wire if self.wire is not None else OpenAIWire(self.json_mode)


@dataclass(slots=True)
class ClientStats:
    """What this client sent. Cached requests never reach it."""

    requests_sent: int = 0
    answered: int = 0
    seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    context_refused: int = 0
    """Requests not sent because they would not fit the context window."""
    context_full: int = 0
    """Answers whose prompt plus output reached the context window (possibly cut)."""

    def snapshot(self) -> ClientStats:
        return ClientStats(
            self.requests_sent,
            self.answered,
            self.seconds,
            self.input_tokens,
            self.output_tokens,
            self.context_refused,
            self.context_full,
        )


class OpenAICompatClient:
    """An LLMClient over one provider and model, in the provider's wire format."""

    def __init__(
        self,
        provider: ProviderConfig,
        quota: QuotaGate,
        http: httpx.AsyncClient,
        sleep: Callable[[float], Awaitable[None]],
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._provider = provider
        self._wire = provider.wire_format()
        self._quota = quota
        self._http = http
        self._sleep = sleep
        self._monotonic = monotonic
        self.stats = ClientStats()

    @property
    def model(self) -> str:
        return self._provider.model

    @property
    def requests_sent(self) -> int:
        return self.stats.requests_sent

    async def complete(self, request: LLMRequest) -> LLMResponse:
        provider = self._provider
        key = provider.api_key()
        if not key:
            raise ProviderUnavailableError(provider.name)
        self._check_context(request)
        if not self._quota.allow(provider.name, request.model, estimate_tokens(request)):
            raise QuotaExhaustedError(provider.name, request.model)
        body = self._wire.body(request, provider.settings)
        started = self._monotonic()
        data = await self._post_with_retries(key, body, request.model)
        answer = self._wire.parse(data, provider.name)
        self._account(started, answer.response, answer.context_used)
        self._quota.record(provider.name, request.model, answer.response.usage)
        return answer.response

    def _check_context(self, request: LLMRequest) -> None:
        available = self._provider.settings.context_tokens
        if available is None:
            return
        needed = context_estimate(request)
        if needed > available:
            self.stats.context_refused += 1
            raise ContextExceededError(self._provider.name, request.model, needed, available)

    def _account(self, started: float, response: LLMResponse, used: int | None) -> None:
        stats = self.stats
        stats.answered += 1
        stats.seconds += self._monotonic() - started
        stats.input_tokens += response.usage.input_tokens
        stats.output_tokens += response.usage.output_tokens
        available = self._provider.settings.context_tokens
        if used is not None and available is not None and used >= available:
            stats.context_full += 1

    async def _post_with_retries(self, key: str, body: JsonObject, model: str) -> JsonObject:
        provider = self._provider
        for attempt in range(MAX_RETRIES + 1):
            status, data, retry_after = await self._post(key, body)
            if status == HTTP_OK:
                return data
            if status != HTTP_TOO_MANY:
                raise ProviderHTTPError(provider.name, status)
            if retry_after is not None and retry_after > MAX_RETRY_AFTER_SECONDS:
                break
            if attempt < MAX_RETRIES:
                wait = _backoff(provider.backoff_seconds, attempt)
                await self._sleep(max(wait, retry_after or 0.0))
        self._quota.exhausted(provider.name, model)
        raise QuotaExhaustedError(provider.name, model)

    async def _post(self, key: str, body: JsonObject) -> tuple[int, JsonObject, float | None]:
        provider = self._provider
        url = self._wire.url(provider.base_url, provider.model)
        headers = {**self._wire.auth_headers(key), "Content-Type": "application/json"}
        self.stats.requests_sent += 1
        try:
            async with self._http.stream(
                "POST",
                url,
                content=encode_body(body),
                headers=headers,
                timeout=provider.timeout_seconds,
            ) as reply:
                if reply.status_code != HTTP_OK:
                    return reply.status_code, {}, retry_after_seconds(reply.headers)
                raw = await self._read_capped(reply)
        except httpx.HTTPError as exc:
            raise ProviderTransportError(provider.name, type(exc).__name__) from None
        return HTTP_OK, self._decode(raw), None

    async def _read_capped(self, reply: httpx.Response) -> bytes:
        limit = self._provider.max_response_bytes
        chunks: list[bytes] = []
        size = 0
        async for chunk in reply.aiter_bytes():
            size += len(chunk)
            if size > limit:
                raise ProviderResponseTooLargeError(self._provider.name, limit)
            chunks.append(chunk)
        return b"".join(chunks)

    def _decode(self, raw: bytes) -> JsonObject:
        try:
            data = json.loads(raw)
        except ValueError:
            raise ProviderHTTPError(self._provider.name, HTTP_OK) from None
        if not isinstance(data, dict):
            raise ProviderHTTPError(self._provider.name, HTTP_OK)
        return data


def encode_body(body: JsonObject) -> bytes:
    """The request body with every key in the order it was built, not sorted.

    A provider that constrains decoding with a JSON Schema writes an object's properties in
    the order the schema lists them. Sorted keys would make a planner write a call's ``args``
    before its ``tool``.
    """
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def retry_after_seconds(headers: httpx.Headers) -> float | None:
    """``Retry-After`` in seconds (a number or an HTTP date); None when absent or unreadable."""
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(when.timestamp() - time.time(), 0.0)


def _backoff(schedule: tuple[float, ...], attempt: int) -> float:
    if not schedule:
        return 0.0
    return schedule[min(attempt, len(schedule) - 1)]


def _prompt_chars(request: LLMRequest) -> int:
    """Characters of the prompt. A JSON schema is not one of them: it constrains decoding
    outside the context (measured on Ollama 0.40.25, 2026-12-21: 29 prompt tokens for the
    same message without a schema and with the whole plan schema)."""
    chars = sum(len(m.content) for m in request.messages)
    chars += sum(len(canonical_json(c.arguments)) for m in request.messages for c in m.tool_calls)
    if request.tools:
        chars += len(canonical_json(list(request.tools)))
    return chars


def estimate_tokens(request: LLMRequest) -> int:
    """A rough estimate for the quota check: prompt characters / 4 plus max tokens."""
    return _prompt_chars(request) // CHARS_PER_TOKEN + request.max_tokens


def context_estimate(request: LLMRequest) -> int:
    """An over-estimate of the context a request needs: prompt / 3 plus max tokens."""
    return -(-_prompt_chars(request) // CONTEXT_CHARS_PER_TOKEN) + request.max_tokens
