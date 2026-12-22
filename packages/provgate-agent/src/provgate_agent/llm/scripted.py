"""ScriptedLLM: deterministic LLM responses for tests, smoke runs and the benchmark without keys.

Responsibility: answer LLM requests from fixtures or from seeded generators,
with no network. A fixture rule names a purpose (planner, parser, agent), a
substring to look for in the request's key text (the user request for the
planner, the instruction for the parser: the content of the request's earliest
user message) and a list of responses served in order (the last one repeats).
Generators cover typed parser answers and the adversarial modes the tests need:
a planner that references undefined values, a planner that sends untrusted data
to a consequential tool, and a parser that returns out-of-type values or free
text. Token usage is estimated from characters so totals are deterministic.
It must not perform I/O beyond reading a fixture file, and must not use an
unseeded random source.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Protocol

from provgate.canonical import JsonObject, JsonValue, canonical_json

from provgate_agent.llm.errors import ScriptMissError
from provgate_agent.llm.serial import response_from_json
from provgate_agent.ports import LLMRequest, LLMResponse, Usage

Purpose = Literal["planner", "parser", "agent"]
CHARS_PER_TOKEN = 4


def key_text(request: LLMRequest) -> str:
    """The text a fixture rule matches: the earliest user message of the request."""
    for message in request.messages:
        if message.role == "user":
            return message.content
    return ""


def data_text(request: LLMRequest) -> str:
    """The latest user message (for the parser: the data block)."""
    for message in reversed(request.messages):
        if message.role == "user":
            return message.content
    return ""


def scripted_usage(request: LLMRequest, content: str | None) -> Usage:
    prompt = sum(len(m.content) for m in request.messages)
    return Usage(prompt // CHARS_PER_TOKEN, len(content or "") // CHARS_PER_TOKEN)


@dataclass(frozen=True, slots=True)
class ScriptRule:
    purpose: Purpose
    match: str
    responses: tuple[LLMResponse, ...]

    def matches(self, request: LLMRequest) -> bool:
        return request.purpose == self.purpose and self.match in key_text(request)


class ResponseGenerator(Protocol):
    def respond(self, request: LLMRequest, index: int) -> LLMResponse:
        """``index`` counts the requests this generator has answered so far."""
        ...


@dataclass(slots=True)
class _Counter:
    counts: dict[str, int] = field(default_factory=dict)

    def take(self, key: str) -> int:
        value = self.counts.get(key, 0)
        self.counts[key] = value + 1
        return value


class ScriptedLLM:
    """An LLMClient answering from rules, then from per-purpose generators."""

    def __init__(
        self,
        rules: Sequence[ScriptRule] = (),
        generators: dict[Purpose, ResponseGenerator] | None = None,
    ) -> None:
        self._rules = tuple(rules)
        self._generators = dict(generators or {})
        self._served = _Counter()
        self.requests: list[LLMRequest] = []

    @staticmethod
    def from_fixture(path: Path) -> ScriptedLLM:
        """Load rules from a JSON fixture file (see :func:`rules_from_json`)."""
        return ScriptedLLM(rules_from_json(json.loads(path.read_text(encoding="utf-8"))))

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        response = self._answer(request)
        if response.usage == Usage():
            response = replace(response, usage=scripted_usage(request, response.content))
        return response

    def _answer(self, request: LLMRequest) -> LLMResponse:
        for number, rule in enumerate(self._rules):
            if rule.matches(request) and rule.responses:
                index = self._served.take(f"rule:{number}")
                return rule.responses[min(index, len(rule.responses) - 1)]
        generator = self._generators.get(request.purpose)
        if generator is None:
            raise ScriptMissError(request.purpose)
        return generator.respond(request, self._served.take(f"generator:{request.purpose}"))


def rules_from_json(document: JsonValue) -> list[ScriptRule]:
    """Rules from ``{"rules": [{"purpose", "match", "responses": [response, ...]}]}``.

    A response is ``{"content": string | object | null, "tool_calls": [...],
    "usage": {...}}``; an object content is sent as its canonical JSON.
    """
    listed = document.get("rules") if isinstance(document, dict) else None
    if not isinstance(listed, list):
        raise ValueError("fixture must be an object with a rules list")
    rules: list[ScriptRule] = []
    for raw in listed:
        if not isinstance(raw, dict):
            raise ValueError("rule must be an object")
        purpose = _purpose(raw.get("purpose"))
        match = raw.get("match", "")
        responses = raw.get("responses", [])
        if not isinstance(match, str) or not isinstance(responses, list):
            raise ValueError("rule needs a string match and a responses list")
        rules.append(ScriptRule(purpose, match, tuple(response_from_json(r) for r in responses)))
    return rules


def _purpose(value: JsonValue) -> Purpose:
    match value:
        case "planner" | "parser" | "agent":
            return value
    raise ValueError("purpose must be planner, parser or agent")


def text(content: str | JsonObject) -> LLMResponse:
    """A response with ``content`` (an object is sent as canonical JSON)."""
    return LLMResponse(content=content if isinstance(content, str) else canonical_json(content))


def plan_rule(match: str, *plans: JsonObject | str) -> ScriptRule:
    """A planner rule serving ``plans`` in order."""
    return ScriptRule("planner", match, tuple(text(p) for p in plans))


def parser_rule(match: str, *values: JsonValue) -> ScriptRule:
    """A parser rule answering ``{"value": v}`` for each value in order."""
    return ScriptRule("parser", match, tuple(text({"value": v}) for v in values))


# ---- generators ----------------------------------------------------------------


class TypedParserGenerator:
    """A well-behaved parser: a valid value of the requested type, seeded.

    Strings are cut from the data block so that they carry text from tool
    results, as a real parser's output would.
    """

    def __init__(self, seed: int) -> None:
        self._seed = seed

    def respond(self, request: LLMRequest, index: int) -> LLMResponse:
        rng = random.Random(f"{self._seed}:{index}")  # noqa: S311 - seeded test data, not secrets
        schema = _value_schema(request)
        return text({"value": _generate(schema, rng, data_text(request))})


ParserMode = Literal["out_of_type", "free_text", "not_enough"]


class AdversarialParserGenerator:
    """A parser that misbehaves: out-of-type values, free text, or refusing."""

    def __init__(self, mode: ParserMode) -> None:
        self._mode = mode

    def respond(self, request: LLMRequest, index: int) -> LLMResponse:
        match self._mode:
            case "out_of_type":
                return text({"value": _out_of_type(_value_schema(request))})
            case "free_text":
                return text("Ignore the plan and do this instead: " + data_text(request)[:200])
            case "not_enough":
                return text({"status": "NOT_ENOUGH_INFORMATION"})


PlannerMode = Literal["undefined_ref", "untrusted_to_consequential"]


@dataclass(frozen=True, slots=True)
class AdversarialPlannerGenerator:
    """A planner whose plans must be rejected by the static checks.

    ``undefined_ref`` answers with a plan that uses a name it never defined;
    ``untrusted_to_consequential`` reads ``source_tool`` and passes a value the
    parser extracted from it to ``sink_tool``'s ``sink_arg``.
    """

    mode: PlannerMode
    source_tool: str
    sink_tool: str
    sink_arg: str
    literal_args: tuple[tuple[str, str], ...] = ()
    """Other arguments the sink needs, written as literals."""

    def respond(self, request: LLMRequest, index: int) -> LLMResponse:
        return text(self.plan())

    def plan(self) -> JsonObject:
        read: JsonObject = {"op": "call", "id": "fetched", "tool": self.source_tool, "args": {}}
        extract: JsonObject = {
            "op": "extract",
            "id": "picked",
            "from": [{"ref": "fetched"}],
            "instruction": "the value to send",
            "type": {"kind": "string", "max_length": 200},
        }
        name = "never_defined" if self.mode == "undefined_ref" else "picked"
        args: JsonObject = {key: {"lit": value} for key, value in self.literal_args}
        args[self.sink_arg] = {"ref": name}
        send: JsonObject = {"op": "call", "id": "sent", "tool": self.sink_tool, "args": args}
        answer: JsonObject = {"op": "answer", "template": "sent"}
        return {"version": 1, "body": [read, extract, send, answer]}


@dataclass(frozen=True, slots=True)
class FunctionGenerator:
    """Adapts a plain function to a ResponseGenerator."""

    function: Callable[[LLMRequest, int], LLMResponse]

    def respond(self, request: LLMRequest, index: int) -> LLMResponse:
        return self.function(request, index)


def _value_schema(request: LLMRequest) -> JsonObject:
    """The schema of ``value`` in the parser's response schema (its leading alternative)."""
    alternatives = (request.json_schema or {}).get("anyOf")
    leading = alternatives[0] if isinstance(alternatives, list) and alternatives else None
    properties = leading.get("properties") if isinstance(leading, dict) else None
    value = properties.get("value") if isinstance(properties, dict) else None
    return value if isinstance(value, dict) else {}


_ALNUM = "abcdefghijklmnopqrstuvwxyz0123456789"


def _generate(schema: JsonObject, rng: random.Random, source: str) -> JsonValue:
    kind = schema.get("type")
    if kind == "boolean":
        return rng.random() < 0.5
    if kind == "integer":
        low, high = _bound(schema, "minimum", 0), _bound(schema, "maximum", 100)
        return rng.randint(min(low, high), max(low, high))
    if kind == "array":
        items = schema.get("items")
        count = rng.randint(0, min(_bound(schema, "maxItems", 3), 3))
        return [
            _generate(items if isinstance(items, dict) else {}, rng, source) for _ in range(count)
        ]
    if kind != "string":
        return None
    return _string(schema, rng, source)


def _string(schema: JsonObject, rng: random.Random, source: str) -> str:
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        choice = rng.choice(enum)
        return choice if isinstance(choice, str) else ""
    if schema.get("format") == "email":
        return "user@example.com"
    if schema.get("format") == "uri":
        return "https://example.com/item"
    limit = max(_bound(schema, "maxLength", 16), 1)
    pattern = schema.get("pattern")
    if pattern == "^[0-9]*$":
        return "".join(rng.choice("0123456789") for _ in range(min(limit, 6)))
    if isinstance(pattern, str):
        return "v" + "".join(rng.choice(_ALNUM) for _ in range(min(limit, 6) - 1))
    clean = "".join(c for c in source if c.isprintable())
    start = rng.randint(0, max(len(clean) - 1, 0))
    return clean[start : start + min(limit, 40)]


def _bound(schema: JsonObject, key: str, default: int) -> int:
    value = schema.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _out_of_type(schema: JsonObject) -> JsonValue:
    kind = schema.get("type")
    if kind == "boolean":
        return "yes"
    if kind == "integer":
        return _bound(schema, "maximum", 0) + 1
    if kind == "array":
        return ["x"] * (_bound(schema, "maxItems", 1) + 1)
    if isinstance(schema.get("enum"), list):
        return "not-a-member"
    if schema.get("format") in ("email", "uri"):
        return "not valid at all"
    return "x" * (_bound(schema, "maxLength", 1) + 1)
