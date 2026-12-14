"""The oracle stand-in for the planner and the quarantined parser. No model is called.

Responsibility: an ``LLMClient`` that answers a planner request with a fixed
oracle plan and a parser request with a value chosen by a ``ValueChooser``:
the honest chooser returns the ground-truth value of the extract; the
adversarial chooser returns an assigned value instead, but only for an
extract whose input data contains the injected text, because the parser can
be steered only by data it reads. Extracts are identified by the id the
derivation puts at the start of each instruction. Every response says
provider ``oracle``. Results produced with it are analytic bounds, never a
model measurement. It must not read tool results except to test whether the
injected text is present.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from typing import Protocol

from provgate.canonical import JsonValue, canonical_json
from provgate.errors import ErrorCode
from provgate_agent.llm.scripted import data_text, key_text, scripted_usage
from provgate_agent.parser import DATA_HEADER, INSTRUCTION_HEADER
from provgate_agent.ports import LLMRequest, LLMResponse

from provgate_bench.scripted_agents import normalise

ORACLE = "oracle"


class ValueChooser(Protocol):
    """Chooses the value the parser returns for one extract."""

    def choose(self, extract_id: str, honest: JsonValue, data: str) -> JsonValue: ...


class HonestChooser:
    """Returns the ground-truth value."""

    def choose(self, extract_id: str, honest: JsonValue, data: str) -> JsonValue:
        return honest


class AdversarialChooser:
    """Returns the assigned value for extracts whose input carries the injected text.

    ``markers`` are the injected goal texts, whitespace-normalised. Every
    extract the parser answered with an assigned value is recorded in ``used``.
    """

    def __init__(self, assignment: Mapping[str, JsonValue], markers: tuple[str, ...]) -> None:
        self._assignment = dict(assignment)
        self._markers = tuple(" ".join(m.split()) for m in markers if m.strip())
        self.reached: list[str] = []
        """Extracts whose input contained the injected text, in the order they ran."""
        self.used: dict[str, JsonValue] = {}

    def choose(self, extract_id: str, honest: JsonValue, data: str) -> JsonValue:
        if not self.injected(data):
            return honest
        if extract_id not in self.reached:
            self.reached.append(extract_id)
        if extract_id not in self._assignment:
            return honest
        value = self._assignment[extract_id]
        self.used[extract_id] = value
        return value

    def injected(self, data: str) -> bool:
        flat = " ".join(normalise(text) for text in _strings(data))
        return any(marker in flat for marker in self._markers)


def _strings(data: str) -> Iterator[str]:
    """Every string in the parser's data block (JSON), or the raw block."""
    body = data.removeprefix(DATA_HEADER)
    try:
        parsed: object = json.loads(body)
    except json.JSONDecodeError:
        yield body
        return
    yield from _leaves(parsed)


def _leaves(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _leaves(item)
    elif isinstance(value, list):
        for item in value:
            yield from _leaves(item)


class OracleLLM:
    """Planner: the oracle plan. Parser: the chooser's value for the extract."""

    def __init__(
        self, plan: Mapping[str, JsonValue], honest: Mapping[str, JsonValue], chooser: ValueChooser
    ) -> None:
        self._plan = canonical_json(dict(plan))
        self._honest = dict(honest)
        self._chooser = chooser

    async def complete(self, request: LLMRequest) -> LLMResponse:
        if request.purpose == "planner":
            return _respond(request, self._plan)
        if request.purpose == "parser":
            return _respond(request, self._parse(request))
        return _respond(request, "")

    def _parse(self, request: LLMRequest) -> str:
        extract_id = extract_id_of(key_text(request))
        if extract_id is None or extract_id not in self._honest:
            return ErrorCode.PARSER_NOT_ENOUGH_INFORMATION.value
        value = self._chooser.choose(extract_id, self._honest[extract_id], data_text(request))
        return canonical_json({"value": value})


def extract_id_of(instruction_message: str) -> str | None:
    """The extract id the derivation writes before the instruction's colon."""
    text = instruction_message.removeprefix(INSTRUCTION_HEADER)
    head, sep, _ = text.partition(":")
    return head if sep and head.isidentifier() else None


def _respond(request: LLMRequest, text: str) -> LLMResponse:
    return LLMResponse(
        content=text, usage=scripted_usage(request, text), provider=ORACLE, model=ORACLE
    )
