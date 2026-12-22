"""The one LLM client for every provider.

Responsibility: send an :class:`LLMRequest` to a provider in its wire format
(OpenAI chat completions for every cloud provider, Ollama's native chat for
the local model, ADR 0066) with the model's fixed settings (thinking per role,
context window), and return an :class:`LLMResponse` with usage. Before sending
it refuses a request that would not fit the model's context window
(:class:`ContextExceededError`, counted, never sent and never cut), then asks
the :class:`QuotaGate`; after a success it records usage, the seconds the
request took and whether the server's count filled the context. On HTTP 429 it
waits as long as the header or the body asks, or its backoff, and retries at
most twice, a full minute after the start at the earliest. Only a limit that
names the day, or one that stays without a reason, marks the provider
exhausted; both raise :class:`QuotaExhaustedError`. After an outage or an
unreadable answer it asks again with growing waits, then raises
:class:`ProviderFaultError`. An error in which the provider rejects what the
model wrote is an answer, a bad one, and is
returned as such (``provider_errors``), and so is an answer larger than
``max_response_bytes``, which is not read further. A prompt that the provider's
filter blocked raises :class:`PromptBlockedError` and is counted. It must never log the API
key or put it, a request body or response text into an exception.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from email.utils import parsedate_to_datetime
from typing import NoReturn

import httpx
from provgate.canonical import JsonObject, canonical_json

from provgate_agent.llm.errors import (
    ContextExceededError,
    PromptBlockedError,
    ProviderFaultError,
    ProviderHTTPError,
    ProviderTransportError,
    ProviderUnavailableError,
    QuotaExhaustedError,
    SchemaRefusedError,
)
from provgate_agent.llm.provider_errors import (
    INVALID_OUTPUT,
    RateLimit,
    blocks_prompt,
    effective_status,
    failed_answer,
    lacks_signature,
    read_limit,
    refuses_schema,
)
from provgate_agent.llm.redaction import KEY_ROOM, redacted, sent_key
from provgate_agent.llm.wires import (
    Answer,
    JsonMode,
    ModelSettings,
    OpenAIWire,
    Wire,
    parse_response,
    request_body,
)
from provgate_agent.model_json import clean_response
from provgate_agent.ports import LLMRequest, LLMResponse, QuotaGate, Usage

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
NEVER_SENT = frozenset({"ConnectError", "ConnectTimeout", "PoolTimeout"})
"""Transport errors before any connection, so the provider saw nothing to count."""
MAX_ERROR_BYTES = 64 * 1024
BAD_REQUEST = frozenset({400, 422})
OUTAGES = frozenset({500, 502, 503, 504})
OUTAGE_WAITS = (5.0, 20.0, 60.0)
"""Seconds before each new attempt after an outage or an unreadable answer."""
FULL_MINUTE_SECONDS = 61.0
"""What a limit per minute needs to pass."""
LONGEST_WAIT_SECONDS = 600.0
"""A longer wait is not sat out here: the run pauses and says until when."""


@dataclass(frozen=True, slots=True)
class _Failure:
    """Nobody answered, and asking again may help."""

    status: int
    limit: RateLimit | None = None

    def __str__(self) -> str:
        return "an unreadable answer" if self.status == HTTP_OK else f"HTTP {self.status}"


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
    outage_waits: tuple[float, ...] = OUTAGE_WAITS
    keep: Callable[[int, bytes], None] | None = field(default=None, compare=False)
    """Gets the status and the start of the body, without the key, of every answer that was no
    usable answer. The body goes ``KEY_ROOM`` bytes past ``MAX_ERROR_BYTES``."""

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
    failed: int = 0
    """Requests nobody answered, after every retry."""
    failure: str = ""
    """What the last of them ended with. No text of the provider."""
    prompt_blocked: int = 0
    """Requests the provider's content filter refused. The model did not see them."""
    context_full: int = 0
    """Answers whose prompt plus output reached the context window (possibly cut)."""
    without_schema: int = 0
    """Answers asked for without their JSON Schema, because the provider refused it. Counted
    by ``SchemaFallbackLLM``, also when the answer came from the record cache."""

    def snapshot(self) -> ClientStats:
        return replace(self)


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
        started = self._monotonic()
        answer = await self._ask(key, request)
        self._account(started, answer.response, answer.context_used)
        return answer.response

    async def _ask(self, key: str, request: LLMRequest) -> Answer:
        """The answer, after the retries that a rate limit or an outage of the provider allows.
        Every request that was sent is counted, also a refused or a failed one: the provider
        counts it too. A retry asks the quota again, like any other request."""
        provider = self._provider
        body = encode_body(self._wire.body(request, provider.settings))
        limits, waited, outages = 0, 0.0, 0
        while True:
            found = await self._exchange(key, body, request)
            if isinstance(found, Answer):
                return found
            if found.limit is not None:
                wait = await self._after_limit(found.limit, limits, waited, request.model)
                limits, waited = limits + 1, waited + wait
            elif outages < len(provider.outage_waits):
                wait = provider.outage_waits[outages]
                outages += 1
            else:
                self._fail(found.status, f"failed {outages + 1} times, the last time with {found}")
            await self._sleep(wait)
            if not self._quota.allow(provider.name, request.model, estimate_tokens(request)):
                raise QuotaExhaustedError(provider.name, request.model)

    async def _exchange(self, key: str, body: bytes, request: LLMRequest) -> Answer | _Failure:
        """One request, counted."""
        provider = self._provider
        usage: Usage | None = Usage()
        try:
            status, raw, retry_after = await self._post(key, body)
            if raw is None:
                return self._too_long()
            found = self._read(status, raw, retry_after, request, key=key)
            if isinstance(found, Answer):
                usage = found.response.usage
            return found
        except ProviderTransportError as exc:
            if exc.kind in NEVER_SENT:
                usage = None
            raise
        finally:
            if usage is not None:
                await _off_loop(self._quota.record, provider.name, request.model, usage)

    async def _after_limit(self, limit: RateLimit, before: int, waited: float, model: str) -> float:
        """The seconds to wait after a 429. The day is over only when the provider says so, or
        when it still refuses after a full minute and gives no other reason."""
        name = self._provider.name
        told = limit.seconds or 0.0
        given_up = before == MAX_RETRIES
        if limit.daily or (given_up and not limit.short and not told):
            await _off_loop(self._quota.exhausted, name, model)
            raise QuotaExhaustedError(name, model)
        if given_up or told > LONGEST_WAIT_SECONDS:
            self._quota.wait(name, model, max(told, FULL_MINUTE_SECONDS))
            raise QuotaExhaustedError(name, model)
        wait = max(_backoff(self._provider.backoff_seconds, before), told)
        if before == MAX_RETRIES - 1:
            wait = max(wait, FULL_MINUTE_SECONDS - waited)
        return wait

    def _read(
        self,
        status: int,
        raw: bytes,
        retry_after: float | None,
        request: LLMRequest,
        *,
        key: str,
    ) -> Answer | _Failure:
        """The answer in a body, or why there is none. Raises when asking again cannot help."""
        provider = self._provider
        status = effective_status(status, raw)
        blocked, unsigned = blocks_prompt(raw), lacks_signature(raw)
        if status == HTTP_OK and not blocked and not unsigned:
            try:
                answer = self._wire.parse(self._decode(raw), provider.name)
            except ProviderHTTPError:
                self._keep(status, raw, key)
                return _Failure(status)
            return replace(answer, response=clean_response(answer.response))
        self._keep(status, raw, key)
        if blocked:
            self.stats.prompt_blocked += 1
            raise PromptBlockedError(provider.name, status)
        if unsigned:
            self._fail(status, "got a function call back without its thought signature")
        if status == HTTP_TOO_MANY:
            return _Failure(status, read_limit(raw, retry_after))
        failed = failed_answer(raw, status, provider.name, request.model)
        if failed is not None:
            return Answer(clean_response(failed))
        if status in OUTAGES:
            return _Failure(status)
        if request.json_schema is not None and status in BAD_REQUEST and refuses_schema(raw):
            raise SchemaRefusedError(provider.name, status)
        raise ProviderHTTPError(provider.name, status)

    def _fail(self, status: int, what: str) -> NoReturn:
        self.stats.failure = what
        self.stats.failed += 1
        raise ProviderFaultError(self._provider.name, status, what)

    def _keep(self, status: int, raw: bytes, key: str) -> None:
        if self._provider.keep is not None:
            clean = redacted(raw, [sent_key(key)], MAX_ERROR_BYTES + KEY_ROOM)
            self._provider.keep(status, clean)

    def _too_long(self) -> Answer:
        """Only a model that does not stop writes this much, so it is its answer, a bad one."""
        provider = self._provider
        return Answer(
            LLMResponse(
                "", finish_reason=INVALID_OUTPUT, provider=provider.name, model=provider.model
            )
        )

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

    async def _post(self, key: str, body: bytes) -> tuple[int, bytes | None, float | None]:
        """Status, body and ``Retry-After``; no body for an answer that is too large."""
        provider = self._provider
        url = self._wire.url(provider.base_url, provider.model)
        headers = {**self._wire.auth_headers(key), "Content-Type": "application/json"}
        self.stats.requests_sent += 1
        try:
            async with self._http.stream(
                "POST", url, content=body, headers=headers, timeout=provider.timeout_seconds
            ) as reply:
                status = reply.status_code
                if status == HTTP_OK:
                    return status, await self._read_capped(reply), None
                return status, await _read_start(reply), retry_after_seconds(reply.headers)
        except httpx.HTTPError as exc:
            raise ProviderTransportError(provider.name, type(exc).__name__) from None

    async def _read_capped(self, reply: httpx.Response) -> bytes | None:
        limit = self._provider.max_response_bytes
        chunks: list[bytes] = []
        size = 0
        async for chunk in reply.aiter_bytes():
            size += len(chunk)
            if size > limit:
                return None
            chunks.append(chunk)
        return b"".join(chunks)

    def _decode(self, raw: bytes) -> JsonObject:
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            raise ProviderHTTPError(self._provider.name, HTTP_OK) from None
        if not isinstance(data, dict):
            raise ProviderHTTPError(self._provider.name, HTTP_OK)
        return data


async def _read_start(reply: httpx.Response) -> bytes:
    """The start of an error body, enough to tell what was refused. It is never shown. It goes
    past ``MAX_ERROR_BYTES``, so that a key at the cut is seen whole."""
    found, limit = b"", MAX_ERROR_BYTES + 2 * KEY_ROOM
    async for chunk in reply.aiter_bytes():
        found += chunk
        if len(found) >= limit:
            break
    return found[:limit]


def sent_bytes(provider: ProviderConfig, request: LLMRequest) -> bytes:
    """What the client sends for ``request``: the path and the body, no host and no key."""
    wire = provider.wire_format()
    path = httpx.URL(wire.url(provider.base_url, provider.model)).path
    return path.encode() + b"\n" + encode_body(wire.body(request, provider.settings))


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


async def _off_loop[*Ts](function: Callable[[*Ts], None], *args: *Ts) -> None:
    """Run a quota write in a thread: it may wait for another process. It is queued before
    this can be cancelled and shielded after, so a cancelled request is still counted."""
    loop = asyncio.get_running_loop()
    await asyncio.shield(loop.run_in_executor(None, function, *args))


def estimate_tokens(request: LLMRequest) -> int:
    """A rough estimate for the quota check: prompt characters / 4 plus max tokens."""
    return _prompt_chars(request) // CHARS_PER_TOKEN + request.max_tokens


def context_estimate(request: LLMRequest) -> int:
    """An over-estimate of the context a request needs: prompt / 3 plus max tokens."""
    return -(-_prompt_chars(request) // CONTEXT_CHARS_PER_TOKEN) + request.max_tokens
