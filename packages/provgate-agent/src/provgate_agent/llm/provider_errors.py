"""Reading a provider's error body: whose fault was it?

Responsibility: tell the kinds of error answer apart. The model wrote
something the provider could not turn into an answer (``failed_answer``): that
is an answer of the model, a bad one, and must be scored like a bad answer that
arrives with HTTP 200. The provider cannot work with the request's JSON Schema
(``refuses_schema``): only when it says so itself, by a parameter it names or in
a sentence about the schema. A content filter of the provider stopped the
prompt before the model saw it (``blocks_prompt``): nobody answered, so there
is nothing to score. A 429 says how long to wait and which limit was reached
(``read_limit``). An error can also come inside a 200 (``effective_status``).
Everything else is none of these. Only the fields of an
error object are read, never an echo of the request. This module must not put
the provider's text into an exception or a log.

What providers send, read on 2026-12-22:

- Groq: HTTP 400 "Generated JSON does not match the expected schema. Please
  adjust your prompt." for a schema in best-effort mode, and HTTP 400 with the
  model's text in ``failed_generation`` for a tool call that is not valid
  (console.groq.com/docs/structured-outputs, /docs/tool-use/local-tool-calling).
  The codes ``json_validate_failed`` and ``tool_use_failed`` are not on those
  pages; they are accepted as well.
- Ollama: its parsers for tool calls (model/parsers/qwen3.go, qwen3coder.go,
  harmony/harmonyparser.go) return "failed to parse JSON", "empty function name",
  "error parsing tool call" and Go's "XML syntax error on line";
  server/routes.go sends that text as the error, with no status of its own.
- OpenRouter: an upstream's error in ``error.metadata.raw``, as text or as an
  object. An answer with ``finish_reason`` "error" ended because the upstream
  failed.
- Limits: Google sends ``QuotaFailure`` with a ``quotaId`` such as
  ``GenerateRequestsPerDayPerProjectPerModel-FreeTier`` and ``RetryInfo`` with a
  ``retryDelay``; these are not on its documentation pages but in error bodies
  shown on its developer forum (discuss.ai.google.dev/t/96899, /t/109918), where
  a daily quota can come with a delay of seconds. Groq names "tokens per day
  (TPD)" and "Please try again in 7m12s" in the message, OpenRouter
  "free-models-per-day".
- Gemini: an answer with HTTP 200 and a ``finishReason`` (see ``gemini``); a
  blocked prompt has ``promptFeedback.blockReason`` and no candidate.
- OpenRouter: HTTP 403 with ``error.metadata.error_type``, which is
  ``content_policy_violation`` for a filter that runs apart from the model
  (with ``reasons`` and ``flagged_input``) and ``refusal`` when the model itself
  declined, which is an answer. A 403 without these is about the account.
- Google does not document what its OpenAI-compatible route sends for a blocked
  prompt. A ``content_filter`` finish with no text, call, refusal, output or
  reasoning token is read as one: the model wrote nothing. ``RECITATION`` is about
  what the model was writing, so it is an answer.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass

from provgate.canonical import JsonObject, JsonValue

from provgate_agent.llm.wires import HTTP_OK, read_count
from provgate_agent.ports import LLMResponse

INVALID_OUTPUT = "invalid_output"
"""The finish reason of an answer the provider rejected as the model's mistake."""
_ANSWER_CODES = frozenset({"json_validate_failed", "tool_use_failed"})
_ANSWER_FAILED = re.compile(
    r"generated json does not match|failed to (generate|validate) json|failed to call a function",
    re.IGNORECASE,
)
_CALL_UNREADABLE = re.compile(
    r"error parsing tool call|failed to parse json: |empty function name"
    r"|xml syntax error on line ",
    re.IGNORECASE,
)
"""Ollama's words. In a 400 they could be about the request, so they are not read there."""
_SCHEMA_NAME = r"(json[ _]schema|response[ _]?format|response_(json_)?schema|structured outputs?)"
_REFUSED = re.compile(
    rf"\bnot support (the )?(parameter |feature )?[`'\"]?{_SCHEMA_NAME}"
    rf"|\b{_SCHEMA_NAME}[`'\"]?( [`'\"]?json_schema[`'\"]?)? ((is|are) )?"
    r"(not (currently )?supported|unsupported)"
    r"|\bschema (is|are) too (complex|large|deep)"
    r"|\bschema produces a constraint that has too many states"
    r"|\bschema\b[^.]{0,60} exceeds the maximum (allowed )?(nesting )?depth"
    rf"|\binvalid (json )?schema for {_SCHEMA_NAME}"
    r"|\bunknown name \S+ at '[\w.\[\]]*(response_?(json_?)?schema|response_?format)",
    re.IGNORECASE,
)
BAD_GATEWAY = 502
FAILURES = (400, 600)
MAX_NESTED = 5
_SIGNATURE = re.compile(r"thought[_ ]?signature", re.IGNORECASE)
_PER_DAY = re.compile(r"per[ _-]?day|\b[RT]PD\b|\bdaily\b", re.IGNORECASE)
_PER_MINUTE = re.compile(r"per[ _-]?min|\b[RT]PM\b", re.IGNORECASE)
_RETRY_IN = re.compile(r"(?:retry|try again) in ([\dhms.]+[hms])", re.IGNORECASE)
_DURATION = re.compile(r"(?:([\d]+)h)?(?:(\d+)m(?!s))?(?:(\d+(?:\.\d+)?)s)?(?:(\d+(?:\.\d+)?)ms)?")
_REFUSAL = "refusal"
_RECITATION = "RECITATION"
"""Google's reason for stopping an answer that repeats a known text: the model was writing it."""
_FILTER = frozenset({"content_filter", "content_policy_violation"})
_SCHEMA_CODES = frozenset({"invalid_json_schema", "unsupported_json_schema"})


@dataclass(frozen=True, slots=True)
class ErrorBody:
    message: str
    code: str
    generation: str | None
    """What the model wrote, when the provider returns it."""
    kind: str = ""
    """OpenRouter's ``error_type``."""
    flagged: bool = False
    """The error names the reasons for which the input was flagged."""


def failed_answer(raw: bytes, status: int, provider: str, model: str) -> LLMResponse | None:
    """The model's own bad answer inside an error body, or None when it is no such error."""
    about_the_request = status in (400, 422)
    for error in read_errors(raw):
        if (
            error.generation
            or error.kind == _REFUSAL
            or error.code in _ANSWER_CODES
            or _ANSWER_FAILED.match(error.message)
            or (not about_the_request and _CALL_UNREADABLE.match(error.message))
        ):
            return LLMResponse(
                content=error.generation or "",
                finish_reason=INVALID_OUTPUT,
                provider=provider,
                model=model,
            )
    return None


def blocks_prompt(raw: bytes) -> bool:
    """True when the provider's own filter refused the prompt, in an error or a 200 body."""
    errors = read_errors(raw)
    if any(e.kind == _REFUSAL for e in errors):  # the model declined, whatever else is named
        return False
    if any(e.flagged or e.kind in _FILTER or e.code in _FILTER for e in errors):
        return True
    document = _document(raw)
    return isinstance(document, dict) and (_no_candidate(document) or _filtered_empty(document))


def _no_candidate(document: JsonObject) -> bool:
    feedback = document.get("promptFeedback")
    reason = feedback.get("blockReason") if isinstance(feedback, dict) else None
    return bool(reason) and not document.get("candidates")


def _filtered_empty(document: JsonObject) -> bool:
    choices, usage = document.get("choices"), document.get("usage")
    choice = choices[0] if isinstance(choices, list) and choices else None
    finish = choice.get("finish_reason") if isinstance(choice, dict) else None
    if not isinstance(choice, dict) or not isinstance(finish, str):
        return False
    message = choice.get("message")
    wrote = isinstance(message, dict) and any(
        message.get(part) for part in ("content", "tool_calls", "refusal")
    )
    if wrote or (isinstance(usage, dict) and _counts_output(usage)):
        return False
    said = f"{finish} {choice.get('native_finish_reason')}"
    return finish.startswith("content_filter") and _RECITATION not in said.upper()


def _counts_output(usage: JsonObject) -> bool:
    """The model wrote or thought something. Thinking can be left out of the completion count."""
    details = usage.get("completion_tokens_details")
    thought = read_count(details.get("reasoning_tokens")) if isinstance(details, dict) else 0
    total, sent = read_count(usage.get("total_tokens")), read_count(usage.get("prompt_tokens"))
    return bool(read_count(usage.get("completion_tokens")) or thought or total > sent)


def refuses_schema(raw: bytes) -> bool:
    """True only when the provider itself says that it cannot use the schema."""
    return any(
        error.code in _SCHEMA_CODES or _REFUSED.search(error.message) for error in read_errors(raw)
    )


def read_errors(raw: bytes) -> list[ErrorBody]:
    return list(_errors(_document(raw)))


def _errors(document: JsonValue, depth: int = 0) -> Iterator[ErrorBody]:
    """The error of a body and, after it, the upstream's error that a router passes on."""
    error = _error_of(document)
    if isinstance(error, str):
        yield ErrorBody(error, "", None)
    if not isinstance(error, dict):
        return
    found = error.get("metadata")
    metadata = found if isinstance(found, dict) else {}
    yield ErrorBody(
        _text(error, "message"),
        _text(error, "code").lower(),
        _generation(error),
        _text(metadata, "error_type"),
        bool(metadata.get("reasons") or metadata.get("flagged_input")),
    )
    upstream = metadata.get("raw")
    if isinstance(upstream, str):
        yield from read_errors(upstream.encode("utf-8", errors="replace"))
    elif isinstance(upstream, dict) and depth < MAX_NESTED:
        yield from _errors(upstream, depth + 1)


def _error_of(document: JsonValue) -> JsonValue:
    """The error of a body: at its top, wrapped in a list (Google's OpenAI-compatible route) or
    in the choice (OpenRouter)."""
    if isinstance(document, list):
        document = document[0] if document else None
    if not isinstance(document, dict):
        return None
    if "error" in document:
        return document["error"]
    return _choice(document).get("error")


def _choice(document: JsonObject) -> JsonObject:
    choices = document.get("choices") or document.get("candidates")
    choice = choices[0] if isinstance(choices, list) and choices else None
    return choice if isinstance(choice, dict) else {}


def effective_status(status: int, raw: bytes) -> int:
    """The status an answer really has: a router can put its upstream's failure in a 200."""
    if status != HTTP_OK:
        return status
    document = _document(raw)
    error = _error_of(document)
    if error is None:
        ended = isinstance(document, dict) and _choice(document).get("finish_reason") == "error"
        return BAD_GATEWAY if ended else status
    code = error.get("code") if isinstance(error, dict) else None
    is_status = isinstance(code, int) and FAILURES[0] <= code < FAILURES[1]
    return code if is_status and isinstance(code, int) else BAD_GATEWAY


def lacks_signature(raw: bytes) -> bool:
    """Gemini 3 wants each function call back with its thought signature. Losing one is this
    client's fault, whether Google says so in an error or in a finish reason."""
    document = _document(raw)
    choice = _choice(document) if isinstance(document, dict) else {}
    finish = choice.get("finish_reason") or choice.get("finishReason")
    said = [finish if isinstance(finish, str) else "", *(e.message for e in read_errors(raw))]
    return any(_SIGNATURE.search(text) for text in said)


@dataclass(frozen=True, slots=True)
class RateLimit:
    """What a 429 says about itself."""

    seconds: float | None
    """How long to wait, when the provider says so."""
    daily: bool
    """It names a quota of the day."""
    short: bool
    """It names a quota of the minute."""


def read_limit(raw: bytes, retry_after: float | None) -> RateLimit:
    text, waits = " ".join(e.message for e in read_errors(raw)), []
    error = _error_of(_document(raw))
    details = error.get("details") if isinstance(error, dict) else None
    for detail in details if isinstance(details, list) else []:
        if isinstance(detail, dict):
            violations = detail.get("violations")
            for violation in violations if isinstance(violations, list) else []:
                quota = violation.get("quotaId") if isinstance(violation, dict) else None
                text += f" {quota}"
            waits.append(read_duration(str(detail.get("retryDelay", ""))))
    asked = _RETRY_IN.search(text)
    waits += [retry_after, read_duration(asked[1]) if asked else None]
    known = [w for w in waits if w is not None]
    daily = bool(_PER_DAY.search(text))
    return RateLimit(max(known, default=None), daily, bool(_PER_MINUTE.search(text)))


def read_duration(text: str) -> float | None:
    """Seconds in ``41s``, ``41.5s``, ``7m12.5s``, ``1h2m`` or ``250ms``; None for other text."""
    found = _DURATION.fullmatch(text)
    if not found or not text:
        return None
    hours, minutes, seconds, millis = (float(part or 0) for part in found.groups())
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def _document(raw: bytes) -> JsonValue:
    try:
        document: JsonValue = json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, RecursionError):
        return None
    return document


def _text(error: JsonObject, key: str) -> str:
    value = error.get(key)
    return value if isinstance(value, str) else ""


def _generation(error: JsonObject) -> str | None:
    value = error.get("failed_generation")
    if value is None or isinstance(value, str):
        return value
    return json.dumps(value)
