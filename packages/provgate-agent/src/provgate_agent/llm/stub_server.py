"""A local stand-in for OpenAI-compatible providers and Ollama, for tests.

Responsibility: serve HTTP on 127.0.0.1 (an ephemeral port, in a background
thread) so the real LLM client, the quota ledger and the scheduler can be run
against a provider in ``make check``. Replies are scripted: a queue of
:class:`StubReply` values is served in order, then a default responder answers
by request shape (a final answer to an agent, a one-node plan to a planner,
``NOT_ENOUGH_INFORMATION`` to a parser). A reply can be a 429 with
``Retry-After``, slow, malformed JSON or oversized. Builders produce answers
in the shapes Gemini, OpenRouter, Groq and Ollama return (Ollama's
OpenAI-compatible answer carries ``reasoning``; its native answer carries
``message.thinking`` and tool calls without ids; Gemini's native answer carries
thought signatures, and a request that returns a call without one gets a 400).
It also answers Ollama's ``/api/tags``, ``/api/show``, ``/api/ps`` and
``/api/version``. Every request received is kept for assertions. It must never
be used outside tests and never listen on anything but 127.0.0.1.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Literal

from provgate.canonical import JsonObject, JsonValue

Flavour = Literal["openai", "gemini", "openrouter", "groq", "ollama"]
MINIMAL_PLAN = '{"version": 1, "body": [{"op": "answer", "template": "done"}]}'
GEMINI_PATH = ":generateContent"
CHAT_PATHS = ("/chat/completions", "/api/chat", GEMINI_PATH)
NOT_ENOUGH = '{"status": "NOT_ENOUGH_INFORMATION"}'


@dataclass(frozen=True, slots=True)
class StubReply:
    status: int = 200
    body: bytes = b"{}"
    headers: Mapping[str, str] = field(default_factory=dict)
    delay_seconds: float = 0.0

    @staticmethod
    def of(document: JsonValue, status: int = 200, delay_seconds: float = 0.0) -> StubReply:
        return StubReply(status, json.dumps(document).encode(), {}, delay_seconds)


@dataclass(frozen=True, slots=True)
class Received:
    method: str
    path: str
    headers: Mapping[str, str]
    body: JsonValue


# ---- answer shapes --------------------------------------------------------------------


def tool_call(name: str, arguments: JsonObject, call_id: str = "call_1") -> JsonObject:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


def chat_completion(
    content: str | None,
    tool_calls: Sequence[JsonObject] = (),
    flavour: Flavour = "openai",
    usage: tuple[int, int] = (10, 5),
) -> JsonObject:
    """An OpenAI chat-completions answer with what each provider adds to it."""
    calls: list[JsonValue] = [_flavoured_call(c, flavour) for c in tool_calls]
    message: JsonObject = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    choice: JsonObject = {
        "index": 0,
        "message": message,
        "finish_reason": "tool_calls" if calls else "stop",
    }
    document: JsonObject = {
        "id": "chatcmpl-stub",
        "object": "chat.completion",
        "created": 0,
        "model": "stub-model",
        "choices": [choice],
        "usage": {
            "prompt_tokens": usage[0],
            "completion_tokens": usage[1],
            "total_tokens": usage[0] + usage[1],
        },
    }
    _add_flavour(document, message, choice, flavour)
    return document


def _flavoured_call(call: JsonObject, flavour: Flavour) -> JsonObject:
    function = call.get("function")
    function = dict(function) if isinstance(function, dict) else {}
    function["arguments"] = json.dumps(function.get("arguments", {}))
    out: JsonObject = {**call, "function": function}
    if flavour == "gemini":
        out["extra_content"] = {"google": {"thought_signature": "c2lnbmF0dXJl"}}
    return out


def _add_flavour(
    document: JsonObject, message: JsonObject, choice: JsonObject, flavour: Flavour
) -> None:
    usage = document["usage"]
    assert isinstance(usage, dict)
    if flavour == "ollama":
        document["system_fingerprint"] = "fp_ollama"
        message["reasoning"] = "Okay, the user wants an answer."
    elif flavour == "openrouter":
        document["provider"] = "StubRoute"
        choice["native_finish_reason"] = choice["finish_reason"]
        message["reasoning"] = "summary"
        message["reasoning_details"] = [{"type": "reasoning.summary", "summary": "summary"}]
        usage["cost"] = 0
        usage["completion_tokens_details"] = {"reasoning_tokens": 3}
    elif flavour == "groq":
        document["x_groq"] = {"id": "req_stub"}
        usage["queue_time"] = 0.01
        message["reasoning"] = "thinking"
    elif flavour == "gemini":
        document["model"] = "models/stub-model"


def ollama_chat(
    content: str,
    tool_calls: Sequence[JsonObject] = (),
    thinking: str | None = None,
    prompt_tokens: int = 10,
    output_tokens: int = 5,
) -> JsonObject:
    """Ollama's native ``/api/chat`` answer: arguments are objects and calls carry no id."""
    message: JsonObject = {"role": "assistant", "content": content}
    if thinking is not None:
        message["thinking"] = thinking
    if tool_calls:
        message["tool_calls"] = [{"function": c["function"]} for c in tool_calls]
    return {
        "model": "stub-model",
        "created_at": "2026-12-14T00:00:00Z",
        "message": message,
        "done": True,
        "done_reason": "stop",
        "total_duration": 1,
        "prompt_eval_count": prompt_tokens,
        "eval_count": output_tokens,
    }


def gemini_content(
    content: str | None,
    tool_calls: Sequence[JsonObject] = (),
    usage: tuple[int, int, int] = (10, 5, 0),
) -> JsonObject:
    """Gemini's native answer: the leading call of a step carries the thought signature."""
    parts: list[JsonValue] = [{"text": "a thought", "thought": True}]
    if content is not None:
        parts.append({"text": content})
    for index, call in enumerate(tool_calls):
        function = call["function"]
        assert isinstance(function, dict)
        part: JsonObject = {
            "functionCall": {
                "id": call["id"],
                "name": function["name"],
                "args": function["arguments"],
            }
        }
        if index == 0:
            part["thoughtSignature"] = "c2lnbmF0dXJl"
        parts.append(part)
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}],
        "usageMetadata": {
            "promptTokenCount": usage[0],
            "candidatesTokenCount": usage[1],
            "thoughtsTokenCount": usage[2],
        },
        "modelVersion": "stub-model",
    }


def unsigned_gemini_step(body: JsonValue) -> bool:
    """True when a model turn's leading function call lacks its signature: Gemini 3 answers 400."""
    contents = body.get("contents") if isinstance(body, dict) else None
    for turn in contents if isinstance(contents, list) else []:
        parts = turn.get("parts") if isinstance(turn, dict) else None
        calls = [
            p
            for p in (parts if isinstance(parts, list) else [])
            if isinstance(p, dict) and "functionCall" in p
        ]
        if calls and "thoughtSignature" not in calls[0]:
            return True
    return False


def openrouter_error_in_choice(code: int = 502) -> JsonObject:
    """OpenRouter can answer HTTP 200 with the upstream's error inside the choice."""
    return {
        "id": "gen-stub",
        "choices": [
            {"index": 0, "error": {"code": code, "message": "upstream failed"}, "message": {}}
        ],
    }


# ---- default answers by request shape ------------------------------------------------------


def asks_for_a_value(body: JsonValue) -> bool:
    """A parser's request: its response schema names the fixed NOT_ENOUGH_INFORMATION code."""
    request = body if isinstance(body, dict) else {}
    schemas = [request.get(key) for key in ("response_format", "format", "generationConfig")]
    return "NOT_ENOUGH_INFORMATION" in json.dumps(schemas)


def default_answer(path: str, body: JsonValue) -> StubReply:
    """A final answer to an agent, a one-node plan to a planner, no value to a parser."""
    request = body if isinstance(body, dict) else {}
    if request.get("tools"):
        content = "done"
    elif asks_for_a_value(body):
        content = NOT_ENOUGH
    else:
        content = MINIMAL_PLAN
    if path.endswith(GEMINI_PATH):
        if unsigned_gemini_step(body):
            return StubReply.of({"error": {"code": 400}}, status=400)
        return StubReply.of(gemini_content(content))
    if path.endswith("/api/chat"):
        return StubReply.of(ollama_chat(content))
    return StubReply.of(chat_completion(content))


# ---- the server ---------------------------------------------------------------------------


@dataclass(slots=True)
class OllamaState:
    """What the stub reports for Ollama's own endpoints."""

    models: list[JsonObject] = field(default_factory=list)
    loaded: list[JsonObject] = field(default_factory=list)
    capabilities: dict[str, list[str]] = field(default_factory=dict)


class StubProvider:
    """The scripted server. ``url`` is ``http://127.0.0.1:<port>``."""

    def __init__(self, responder: Callable[[str, JsonValue], StubReply] = default_answer) -> None:
        self.replies: deque[StubReply] = deque()
        self.received: list[Received] = []
        self.ollama = OllamaState()
        self._responder = responder
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def queue(self, *replies: StubReply) -> None:
        self.replies.extend(replies)

    def chat_requests(self) -> list[Received]:
        return [r for r in self.received if r.path.endswith(CHAT_PATHS)]

    def start(self) -> StubProvider:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def answer(self, method: str, path: str, headers: Mapping[str, str], raw: bytes) -> StubReply:
        try:
            body: JsonValue = json.loads(raw) if raw else None
        except ValueError:
            body = None
        with self._lock:
            self.received.append(Received(method, path, dict(headers), body))
            if path.startswith("/api/") and not path.endswith("/api/chat"):
                return self._ollama(path, body)
            if self.replies:
                return self.replies.popleft()
        return self._responder(path, body)

    def _ollama(self, path: str, body: JsonValue) -> StubReply:
        state = self.ollama
        if path == "/api/tags":
            return StubReply.of({"models": list[JsonValue](state.models)})
        if path == "/api/ps":
            return StubReply.of({"models": list[JsonValue](state.loaded)})
        if path == "/api/version":
            return StubReply.of({"version": "0.0.0-stub"})
        if path == "/api/show" and isinstance(body, dict):
            name = body.get("model")
            capabilities = state.capabilities.get(name if isinstance(name, str) else "", [])
            return StubReply.of({"capabilities": list(capabilities)})
        return StubReply.of({"error": "not found"}, status=404)


def _handler(stub: StubProvider) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            self._serve("GET")

        def do_POST(self) -> None:
            self._serve("POST")

        def _serve(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            reply = stub.answer(method, self.path, dict(self.headers.items()), raw)
            if reply.delay_seconds:
                time.sleep(reply.delay_seconds)
            try:
                self._send(reply)
            except OSError:
                self.close_connection = True  # the client gave up waiting

        def _send(self, reply: StubReply) -> None:
            self.send_response(reply.status)
            self.send_header("Content-Type", "application/json")
            for name, value in reply.headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(reply.body)))
            self.end_headers()
            self.wfile.write(reply.body)
            self.wfile.flush()

        def log_message(self, format: str, *args: object) -> None:
            """Quiet."""

    return Handler


@contextmanager
def running_stub(
    responder: Callable[[str, JsonValue], StubReply] = default_answer,
) -> Iterator[StubProvider]:
    stub = StubProvider(responder).start()
    try:
        yield stub
    finally:
        stub.stop()
